# Monitoring IoT des réfrigérateurs à réactifs

Un capteur ESP8266 + DHT11 mesure la température et l'humidité d'un réfrigérateur et envoie les relevés à un
serveur qui déclenche les alertes. Le dépôt contient deux chaînes indépendantes du même projet.

| Dossier | Rôle |
|---|---|
| `capteur_frigo_kit/` | Programme du capteur (Arduino IDE, NodeMCU 1.0) et petit serveur de test |
| `serveur_monitoring/` | **Chaîne 1, le produit du labo** : FastAPI + SQLite, port 8080. Reçoit le capteur, alertes 2–8 °C N1 → N2 → N3 avec ACK (ntfy, Telegram, WhatsApp, appels), tickets, journal d'audit, rapports PDF |
| `tp_django_alertes/` | **Chaîne 2, TP de cours** : Django REST, port 8000. Au-dessus de 25 °C, un e-mail Gmail et un message Telegram |

Le capteur n'envoie qu'à la chaîne 1 (`POST /api/v1/mesures`). La chaîne 2 reçoit ses mesures sur `POST /api/post`
(`{"temp": 30, "hum": 50}`).

## Démarrer

**Capteur** : copier `capteur_frigo_kit/capteur_frigo/config.exemple.h` en `config.h`, remplir le Wi-Fi et
l'adresse du serveur, puis téléverser. Détails : `capteur_frigo_kit/LISEZMOI.md`.

**Chaîne 1** (Windows) : double-clic sur `serveur_monitoring/demarrer.bat` (installe puis démarre ; crée `.env`
depuis `.env.exemple`). Tableau de bord : http://localhost:8080. Guide complet : `serveur_monitoring/LISEZMOI.md`.

```bash
cd serveur_monitoring
python -m venv .venv
.venv\Scripts\python -m pip install -r requirements.txt pytest
.venv\Scripts\python -m pytest -q
```

**Chaîne 2** :

```bash
cd tp_django_alertes
python -m venv .venv
.venv\Scripts\pip install -r requirements.txt
copy .env.exemple .env
.venv\Scripts\python manage.py migrate
.venv\Scripts\python manage.py test DHT
.venv\Scripts\python manage.py runserver
```

## Secrets

Les fichiers `.env`, `config.h` et `serveur_monitoring/donnees/` (base, clé secrète, mot de passe admin,
sauvegardes) ne sont **pas** dans Git. Seuls les modèles (`.env.exemple`, `config.exemple.h`) le sont : les vraies
valeurs se transmettent en privé.
