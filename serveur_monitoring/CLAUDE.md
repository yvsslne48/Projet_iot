# Monitoring des réfrigérateurs à réactifs

Contexte pour Claude Code. Le projet a été construit avec Claude ; ce fichier résume ce qu'il faut savoir
avant de modifier le code. Le guide d'utilisation complet est dans `LISEZMOI.md`.

## Le projet

- Laboratoire médical au Maroc. Les réactifs doivent rester entre **2 et 8 °C** et sont **perdus après 10 h**
  hors plage. Le laboratoire est accrédité : **traçabilité complète** de chaque mesure, alerte, ACK et réglage.
- Pilote : **FRIGO-01** avec un capteur ESP8266 (NodeMCU 1.0) + DHT11, qui envoie une mesure toutes les
  20 min (`POST /api/v1/mesures`, `device_id` « LAB1-FRIGO01-T1 », jeton Bearer ; jeton de test
  « jeton-test-frigo01 »). Le programme du capteur est dans un kit séparé (`capteur_frigo_kit`).
  **FRIGO-TEST** est un réfrigérateur virtuel pour les essais (simulation depuis le tableau de bord).
- Le serveur tourne sur un PC Windows du labo (`demarrer.bat`), tableau de bord sur http://localhost:8080.

## Règles d'alerte (demandées par le client, ne pas changer sans accord)

- Compteur : +1 à chaque relevé hors plage, remis à 0 au premier relevé normal.
- **N1** (technicien) prévenu au 1er relevé hors plage, **N2** (superviseur) au 4e, **N3** (directeur) au 7e,
  tant que personne n'a fait l'ACK. Rappels à chaque relevé jusqu'à l'ACK.
- **ACK avec message** (« J'ai vu ») : arrête les rappels et l'escalade.
- Capteur muet 40 min ; alerte des 8 h (à tous, même après un ACK) ; état critique à 10 h (réactifs perdus).
- Seuils réglables dans `monitoring/parametres.py` (`DEFAUTS`), chaque changement avec un motif, au journal.
- **Uniquement des services gratuits** (demande du client).

## Canaux de notification

- **ntfy** : l'alarme principale (priorité 5, bouton « J'ai vu » relayé au serveur, `relais_ntfy.py`).
- **Telegram** (bot privé, `telegram_bot.py`) : informations et **discussion de l'équipe**, sans alarme.
  Seule une réponse à la demande du bot (« répondez à ce message ») devient le message de l'ACK ; le reste est
  relayé aux autres membres. Les groupes sont ignorés.
- **WhatsApp** via CallMeBot (gratuit, sens unique) : chaque personne active son numéro et reçoit une clé
  (`whatsapp_numero`, `whatsapp_cle`). CallMeBot change parfois de numéro : réglage `CALLMEBOT_WHATSAPP`.
- **Appels d'alerte** via CallMeBot (appel vocal Telegram) : seulement N2 et N3, seulement sans ACK
  (`appel_compte`). Un ACK annule les appels encore en file.
- **E-mail** SMTP optionnel.
- Envois par une file (`notifications.py`) : FIFO par personne et canal, nouvelles tentatives espacées,
  refus définitifs (`EnvoiImpossible`), 5 s entre deux envois CallMeBot (`Reporte`).

## Code

- Python ≥ 3.11, FastAPI, SQLAlchemy 2.1, SQLite (WAL), httpx, reportlab. Pas de framework côté page :
  `monitoring/statique/tableau.html` est un seul fichier HTML + JavaScript, sans dépendance externe
  (il doit marcher sur le réseau du labo sans Internet).
- `moteur.py` : règles d'alerte (`ingerer`, `acquitter`). `supervision.py` : tâche de fond (capteur muet,
  durées). `notifications.py` : canaux et file d'envoi. `audit.py` : journal chaîné (SHA-256), tables en
  ajout seul (triggers SQLite). `routes/` : API. `verification.py` : « Tout vérifier ». `vues.py` : données
  du tableau de bord. `rapports_pdf.py` : rapports.
- Noms de variables, fonctions et messages en **français**. Textes du produit en vouvoyant (« vous »).

## Commandes

```
python -m venv .venv
.venv\Scripts\python -m pip install -r requirements.txt pytest
.venv\Scripts\python -m pytest -q          # 77 tests, tous doivent passer
.venv\Scripts\python -m monitoring          # serveur (ou double-clic sur demarrer.bat)
```

Documentation de l'API : http://localhost:8080/docs

## Règles de travail

- Lancer **tous les tests** après chaque changement ; ajouter un test pour chaque comportement nouveau.
- Ne jamais modifier ni supprimer des lignes du journal d'audit ou des mesures : elles sont la preuve pour
  l'accréditation.
- `donnees\` (base `monitoring.db`, clé secrète, sauvegardes) et `.env` appartiennent au labo : ne jamais
  les effacer ni les écraser. Une mise à jour remplace le code et garde ces deux-là.
- Nouvelle colonne dans une table existante : l'ajouter aussi à `COLONNES_AJOUTEES` dans `db.py`
  (`create_all` ne modifie pas les tables déjà créées).
- Ne jamais écrire de secret en clair dans les journaux ni dans l'API (jeton du bot masqué, clé CallMeBot
  jamais renvoyée, notée « modifiée » au journal).
- Nouvelle version : `VERSION` dans `monitoring/__init__.py` et notes de version dans `LISEZMOI.md`.
- Garder `tzdata` à jour (le Maroc est passé à UTC+0 le 20/09/2026 ; fuseau `Africa/Casablanca`).
- Réponses à l'utilisateur : en français, en tutoyant, simplement.

## Idées en attente

- Gérer les comptes (création, mot de passe) depuis le tableau de bord ; aujourd'hui dans /docs.
- Groupe WhatsApp : seulement avec l'API officielle WhatsApp Business (payante).
