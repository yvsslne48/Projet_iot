import asyncio
from datetime import datetime, timedelta
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from monitoring.config import charger_reglages
from monitoring.main import creer_app
from monitoring.modeles import Utilisateur
from monitoring.notifications import traiter_file
from monitoring.securite import hacher_mot_de_passe
from monitoring.temps import iso, maintenant

JETON_CAPTEUR = "jeton-test-frigo01"


class Plateforme:
    """Application de test + raccourcis : utilisateurs, mesures, envoi des notifications."""

    def __init__(self, client: TestClient):
        self.client = client
        self.app = client.app
        self.envoyes = []  # (canal, titre, utilisateur_id) envoyés par les faux expéditeurs
        self.en_panne: set[str] = set()

    def db(self):
        return self.app.state.fabrique_sessions()

    def creer_utilisateur(self, nom, niveau=None, roles="", ntfy="sujet", email=None):
        with self.db() as db, db.begin():
            u = Utilisateur(nom=nom, email=email or f"{nom.lower()}@labo.local", niveau=niveau, roles=roles,
                            ntfy_sujet=ntfy, mot_de_passe_hash=hacher_mot_de_passe("motdepasse123"))
            db.add(u)
            db.flush()
            return u.id

    def connecter(self, email, mdp="motdepasse123"):
        r = self.client.post("/api/v1/auth/connexion", json={"email": email, "mot_de_passe": mdp})
        assert r.status_code == 200, r.text
        return {"Authorization": f"Bearer {r.json()['jeton']}"}

    def mesure(self, temperature, ts: datetime, seq, jeton=JETON_CAPTEUR, **extra):
        corps = {"device_id": "LAB1-FRIGO01-T1", "seq": seq, "ts": iso(ts), "temperature_c": temperature,
                 "humidity_pct": 50.0, "rssi_dbm": -65, "fw": "1.0.0", **extra}
        return self.client.post("/api/v1/mesures", json=corps, headers={"Authorization": f"Bearer {jeton}"})

    def serie(self, temperatures, debut: datetime, pas=timedelta(minutes=20), seq0=1):
        reponses = []
        for i, t in enumerate(temperatures):
            r = self.mesure(t, debut + i * pas, seq0 + i)
            assert r.status_code == 201, r.text
            reponses.append(r.json())
        return reponses

    def envoyer(self, expediteurs=None):
        """Vide la file comme la boucle de fond (un message par destinataire à chaque tour)."""
        async def faux(n):
            if n.canal in self.en_panne:
                raise RuntimeError("canal en panne")
            self.envoyes.append((n.canal, n.titre, n.utilisateur_id))
        expediteurs = expediteurs or {"ntfy": faux, "telegram": faux, "email": faux}
        total = 0
        for _ in range(50):
            envoyes = asyncio.run(traiter_file(self.app.state.fabrique_sessions, expediteurs,
                                               maintenant() + timedelta(days=1)))
            total += envoyes
            if not envoyes:
                break
        return total

    def notifications(self):
        from sqlalchemy import select
        from monitoring.modeles import Notification
        with self.db() as db:
            return [(n.type, n.niveau, n.utilisateur_id, n.statut, n.canal, n.titre)
                    for n in db.scalars(select(Notification).order_by(Notification.id))]


@pytest.fixture
def plateforme(tmp_path: Path, monkeypatch):
    for cle in ("BASE_DE_DONNEES", "TELEGRAM_JETON", "SMTP_HOTE", "NTFY_JETON"):
        monkeypatch.delenv(cle, raising=False)
    monkeypatch.setenv("DOSSIER_DONNEES", str(tmp_path))
    monkeypatch.setenv("TACHES_DE_FOND", "non")
    monkeypatch.setenv("ADMIN_MOT_DE_PASSE", "motdepasse123")
    monkeypatch.setenv("URL_PUBLIQUE", "http://192.168.1.12:8080")
    reglages = charger_reglages(fichier_env=tmp_path / "absent.env")
    app = creer_app(reglages)
    with TestClient(app) as client:
        yield Plateforme(client)


@pytest.fixture
def equipe(plateforme):
    """N1 technicien, N2 superviseur, N3 directeur (aussi qualité)."""
    return {
        "n1": plateforme.creer_utilisateur("Technicien", 1, ntfy="sujet-n1"),
        "n2": plateforme.creer_utilisateur("Superviseur", 2, ntfy="sujet-n2"),
        "n3": plateforme.creer_utilisateur("Directeur", 3, roles="qualite", ntfy="sujet-n3"),
    }
