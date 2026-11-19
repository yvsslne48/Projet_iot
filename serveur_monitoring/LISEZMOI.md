# Serveur de monitoring des réfrigérateurs à réactifs — version 1.6.1

Ce serveur reçoit les relevés du capteur, déclenche les alertes N1 → N2 → N3 avec ACK et message, ouvre un ticket
pour chaque excursion, garde un journal d'audit infalsifiable et produit les rapports PDF/CSV pour l'audit.
Il remplace le petit serveur de test : **le capteur n'a rien à changer** (même adresse, même jeton, même format).

Contenu du dossier :

| Élément | Rôle |
|---|---|
| `demarrer.bat` | Double-clic : installe (la première fois) puis démarre le serveur |
| `.env.exemple` | Modèle des réglages (copié en `.env` au premier démarrage) |
| `monitoring\` | Le serveur (Python, FastAPI + SQLite) |
| `tests\` | 77 tests automatiques des règles d'alerte, de l'ACK, des tickets, du journal, des rapports, de la vérification, de Telegram, de WhatsApp et des appels |
| `CLAUDE.md` | Contexte du projet pour Claude Code : règles, structure, commandes, précautions |
| `docs\` | Captures du tableau de bord et exemple de rapport PDF |

---

## 1. Installer et démarrer (PC Windows du laboratoire)

1. Installez **Python 3.11 ou plus récent** depuis https://www.python.org/downloads/ (cochez
   « Add python.exe to PATH »). Testé avec Python 3.11, 3.13 et 3.14.
2. Décompressez le dossier, par exemple dans `C:\monitoring\serveur_monitoring`.
3. **Arrêtez l'ancien serveur de test** (Ctrl+C dans sa fenêtre) : le nouveau utilise le même port 8080.
4. Double-cliquez sur **`demarrer.bat`**. La première fois, il installe les modules (quelques minutes, Internet
   nécessaire) et crée le fichier `.env`.
5. Si Windows demande d'autoriser Python sur le réseau : cochez **Réseaux privés** et autorisez. Sans cela,
   le capteur ne peut pas envoyer ses relevés.
6. Au premier démarrage, le compte administrateur est créé : **admin@labo.local**. Son mot de passe est affiché
   dans la fenêtre et écrit dans `donnees\mot_de_passe_admin.txt` (supprimez ce fichier après l'avoir noté).

Ouvrez ensuite :

- **Tableau de bord** : http://localhost:8080 (depuis un autre PC ou un téléphone du labo : http://192.168.1.12:8080)
- **Administration et API** : http://localhost:8080/docs

Les relevés du capteur apparaissent dans le tableau de bord dès son prochain envoi.

> Installation manuelle (au lieu de `demarrer.bat`) :
> `py -m venv .venv` puis `.venv\Scripts\python -m pip install -r requirements.txt`
> puis `.venv\Scripts\python -m monitoring`

### Pour que la surveillance ne s'arrête jamais

- **Mise en veille du PC : Jamais** (Paramètres → Système → Alimentation). Un PC en veille ne surveille rien.
- **Démarrage automatique** : touche Windows + R, tapez `shell:startup`, et placez-y un raccourci vers
  `demarrer.bat`. Après une coupure de courant, le serveur repart tout seul à l'ouverture de session.
- **Adresse IP fixe** : réservez l'adresse 192.168.1.12 pour ce PC dans la box (réservation DHCP). Le capteur
  et les liens des notifications utilisent cette adresse.
- **Surveillance du serveur lui-même (recommandé)** : créez un « check » gratuit sur https://healthchecks.io
  (période 5 min), collez son adresse de ping dans `.env` (`PING_SUPERVISION_URL=...`), et faites-le prévenir
  le directeur sur ntfy (intégration « ntfy » de healthchecks.io, avec le sujet du directeur) ou par e-mail.
  Si le PC s'éteint ou si le serveur s'arrête, c'est lui qui alerte.

---

## 2. Créer l'équipe N1 / N2 / N3

Tout se fait depuis http://localhost:8080/docs (page de l'API, utilisable dans le navigateur) :

1. Ouvrez **POST /api/v1/auth/connexion** → *Try it out* → saisissez l'e-mail et le mot de passe de
   l'administrateur → *Execute*. Copiez la valeur de `"jeton"` dans la réponse.
2. Cliquez sur **Authorize** (en haut à droite), collez le jeton, *Authorize*.
3. Ouvrez **POST /api/v1/admin/utilisateurs** → *Try it out*, et créez chaque personne :

```json
{"nom": "Amina (technicienne)", "email": "amina@labo.ma", "mot_de_passe": "au-moins-8-caracteres",
 "niveau": 1, "ntfy_sujet": "labo-amina-7f3k9q2x"}
```

| Personne | `niveau` | `roles` | Reçoit |
|---|---|---|---|
| Technicien | 1 | — | Toutes les alertes dès le 1er relevé hors plage |
| Superviseur | 2 | — | Alertes à partir du 4e relevé sans ACK ; peut clôturer les tickets |
| Directeur | 3 | `["qualite"]` | À partir du 7e relevé sans ACK ; alertes 8 h et 10 h ; rapports et journal |
| Auditeur externe | — | `["auditeur"]` | Rien ; lecture du journal et des rapports (ajoutez `"expire_le"`) |

Le **sujet ntfy** est l'« adresse » du téléphone de la personne : choisissez un nom difficile à deviner
(lettres, chiffres, tirets), car toute personne qui le connaît pourrait lire les alertes.

4. Testez chaque téléphone : **POST /api/v1/admin/utilisateurs/{id}/test-notification**.

Chacun peut ensuite changer son mot de passe ou son sujet : **PATCH /api/v1/auth/moi**
(`{"mot_de_passe_actuel": "...", "nouveau_mot_de_passe": "..."}`). Faites-le aussi pour le compte admin.

---

## 3. Les téléphones : application ntfy (gratuite)

1. Installez **ntfy** (Android : Play Store ou F-Droid ; iPhone : App Store). Android est recommandé : c'est
   la version la plus complète pour les alarmes.
2. **Le plus simple** : dans le tableau de bord (administrateur), « Tout vérifier » affiche un **QR code par
   personne**. Scannez celui de la personne avec l'appareil photo du téléphone et touchez le lien : ntfy s'ouvre
   sur son sujet. Sinon : bouton **+** → saisissez le sujet de la personne (ex. `labo-amina-7f3k9q2x`), serveur
   par défaut `ntfy.sh` → *Subscribe*. Cochez *Instant delivery in doze mode*.
3. **Rendre l'alarme bien audible** (Android) : chaque niveau de priorité de ntfy a son propre réglage de
   notification. Ouvrez les réglages de notification de ntfy (appui long sur l'icône → *Notifications*),
   choisissez la catégorie de **priorité maximale**, mettez une sonnerie forte, activez les notifications
   **flottantes** et **sur l'écran de verrouillage**, et autorisez-la à **passer outre « Ne pas déranger »**.
   Les alertes et rappels sont envoyés en priorité maximale, les retours à la normale en priorité normale, et
   les informations (ACK fait, message d'un collègue) en priorité basse, sans sonnerie.
   **Pour une vraie alarme** : dans ntfy → Paramètres → Notifications, activez **« Keep alerting for highest
   priority »** : chaque alerte sonne en continu jusqu'à ce qu'on appuie sur « J'ai vu » ou qu'on écarte la
   notification. Recommandé pour les téléphones d'astreinte.
4. Désactivez l'**optimisation de la batterie** pour ntfy (Paramètres Android → Applications → ntfy →
   Batterie → Non restreinte), sinon certains téléphones retardent les notifications.
5. **Mode silencieux** (cloche barrée en haut de l'écran) : un téléphone en silencieux ne sonne pas, même en
   priorité maximale. La nuit, utilisez plutôt « Ne pas déranger » en autorisant ntfy à passer outre.
   **Xiaomi, Redmi, Poco** : Paramètres → Applications → Gérer les applications → ntfy → activez
   « Démarrage automatique », mettez l'« Économiseur de batterie » sur « Aucune restriction », et dans
   « Notifications », activez les notifications flottantes et sur l'écran de verrouillage.
6. Vérifiez la sonnerie écran verrouillé : « Tout vérifier » envoie un message de test à chaque personne.

### Faire l'ACK

Chaque alerte a deux boutons :

- **« J'ai vu »** : enregistre l'ACK et arrête les rappels et l'escalade. **Il marche partout** (maison, 4G) :
  le bouton passe par ntfy, le téléphone n'a pas besoin de joindre le PC du labo. Une confirmation discrète
  « ACK enregistré » arrive quelques secondes après.
- **« Écrire mon message »** : ouvre la page où l'on écrit ce qu'on a constaté ou fait. Cette page est sur le PC
  du labo : elle s'ouvre depuis le Wi-Fi du laboratoire. Sinon, écrivez le message plus tard depuis le tableau
  de bord (bouton « Écrire mon message » sur la carte du réfrigérateur), ou répondez au bot Telegram : après
  « J'ai vu », il vous demande votre message (section 9).

Le message est obligatoire pour la traçabilité : il apparaît dans le ticket et dans le rapport d'audit.

---

## 4. Ce que fait le serveur (règles en place)

- Plage autorisée **2,0 à 8,0 °C, bornes comprises**. Pré-alerte « vigilance » sous 2,5 °C ou au-dessus de
  7,5 °C (N1, une fois par entrée dans la zone).
- **Compteur** : +1 à chaque relevé hors plage, remis à 0 au premier relevé normal.
- **N1** au 1er relevé hors plage, **N2** quand le compteur atteint 4, **N3** à 7. Rappel à chaque relevé
  aux niveaux déjà prévenus, **tant que personne n'a fait l'ACK**. Le premier ACK arrête rappels et escalade.
- **8 h** hors plage en continu : alerte à tous les niveaux (il reste environ 2 h). **10 h** : alerte
  critique à tous + qualité, ticket en priorité critique. Ces deux alertes partent **même après l'ACK**.
- **Capteur muet** : aucun relevé pendant 40 min → N1, puis N2 et N3 si personne ne réagit.
- **Appel d'alerte** (s'il est réglé, section 10) : quand l'alerte arrive au superviseur (N2) ou au directeur
  (N3) sans ACK, son téléphone sonne aussi dans Telegram. Un ACK fait avant annule l'appel encore en attente.
- **Retour à la normale** : message aux niveaux prévenus ; le ticket reste ouvert jusqu'à ce que la cause,
  l'impact sur les réactifs et l'action corrective soient renseignés.
- Chaque excursion ouvre un **ticket** (ex. T2026-0001) : ouvert → acquitté → en traitement → résolu → clôturé.
- Les relevés et le journal d'audit sont **en ajout seul** : personne ne peut les modifier ni les supprimer,
  et chaque entrée du journal est chaînée à la précédente (SHA-256). La vérification se fait en un clic.
- Si le capteur renvoie d'un coup des relevés en retard (après une coupure Wi-Fi), le téléphone reçoit
  l'état le plus récent dans l'ordre, sans une rafale de rappels périmés.

Ces seuils se règlent avec **PATCH /api/v1/admin/parametres** (un motif est obligatoire et tracé) :
`intervalle_releve_min` 20, `seuil_n2` 4, `seuil_n3` 7, `delai_muet_min` 40, `duree_alerte_8h_h` 8,
`duree_critique_h` 10.

> Le capteur de test est en **MODE_TEST** (un relevé toutes les 30 s) : l'escalade va donc très vite
> (N2 au bout d'environ 2 min, N3 vers 3 min 30). C'est normal pendant les essais.

---

## 5. Essayer sans toucher au réfrigérateur

**POST /api/v1/simulation** (administrateur) injecte des relevés dans le réfrigérateur virtuel **FRIGO-TEST** :

```json
{"temperatures": [5, 9.5, 9.5, 9.5, 9.5, 9.5, 9.5, 9.5, 5]}
```

L'horloge avance de 20 min par relevé : on voit en quelques secondes l'alerte N1, l'escalade N2 et N3, puis
le retour à la normale. Les messages commencent par **[TEST]**, l'alarme du tableau de bord ne sonne pas, et
les données de test sont exclues des rapports. Les vraies personnes reçoivent ces messages [TEST] :
prévenez l'équipe avant.

Essai « en vrai » : réchauffez le capteur dans la main ; les alertes partent sur les téléphones.

---

## 6. Tableau de bord

http://192.168.1.12:8080 depuis n'importe quel PC ou téléphone du Wi-Fi du labo, avec son compte.
Mise à jour toutes les 15 s. Bandeau rouge et alarme sonore tant qu'une excursion n'a pas d'ACK (cliquez
une fois sur « Activer l'alarme sonore » : les navigateurs l'exigent). L'ACK depuis le tableau de bord
demande toujours le message. Les heures affichées sont celles du laboratoire (Maroc, UTC+0 depuis le
20/09/2026), les mêmes que dans les rapports.

Pour chaque réfrigérateur, **trois cartes** :

- **Température** : la dernière valeur (en rouge hors plage), son âge (« il y a 2 min »), la plage autorisée et
  le bouton **Voir graphe température**.
- **Humidité** : la dernière valeur, son âge, le capteur (signal Wi-Fi, ou « muet ») et le bouton **Voir graphe
  humidité**.
- **Incident** : « ✔ Pas d'incident » (avec le dernier incident), ou l'incident en cours : depuis quand, ticket,
  température max, compteur d'alertes, qui a fait l'ACK (ou « Personne n'a fait l'ACK »), le dernier commentaire,
  et les boutons **Faire l'ACK** / **Écrire mon message** et **Ouvrir le ticket**.

L'**âge de la dernière valeur** avance tout seul, même si la connexion au serveur est perdue. Il passe **en
orange** (« en retard ») quand aucun nouveau relevé n'est arrivé depuis plus de 25 min (20 min attendues + 5 min
de marge), et **en rouge** (« capteur muet ») à partir de 40 min.

- **Graphes** : le bouton d'une carte ouvre le graphe dans une fenêtre, sur 6 h, 24 h, 7 jours ou 30 jours. La
  plage autorisée (2–8 °C) est en vert ; la courbe passe en rouge quand elle en sort ; un trou de données
  (capteur muet, Wi-Fi coupé) laisse un vide. En haut : dernière valeur, minimum, maximum et moyenne de la
  période. Passez la souris (ou le doigt) sur la courbe pour lire chaque relevé ; « Valeurs (Excel) » télécharge
  les mesures de la période. Échap ou ✕ ferme la fenêtre.
- **Archives des incidents** (lien 📁 en haut à droite) : une page avec tous les incidents, ceux en cours en
  premier : ID, date de début, date de fin, durée (j h min s, qui avance en direct pour un incident en cours),
  compteur d'alertes, température max et état (« En cours · sans ACK » en rouge, « En cours · ACK fait » et
  « À compléter » en orange, « Résolu » et « Clôturé » en vert). Les **rapports** sont là aussi : « Rapport PDF
  (30 jours) » et « Mesures (Excel) ». « ← Retour au tableau de bord » ramène aux cartes. Sur téléphone, une
  fiche par incident.
- **Tickets** : cliquez sur une ligne des archives (ou « Ouvrir le ticket » sur la carte Incident). La fenêtre
  montre l'excursion (début, fin, extrême, ACK et messages) et permet d'écrire la cause, la décision sur les
  réactifs, les lots, les actions, puis de passer le ticket en traitement, de le résoudre et (N2, N3 ou qualité)
  de le clôturer. Chaque changement est tracé.
- **Vérification du système** (administrateur, en bas de page) :
  - **Tout vérifier** contrôle en quelques secondes le serveur, la surveillance, le capteur (rythme, jeton,
    étalonnage), la plage, l'équipe N1/N2/N3, le bouton « J'ai vu », les sauvegardes, le journal, le rapport
    et les tickets, et envoie un message de test à chaque personne. Chaque point est marqué ✔, ⚠ ou ✘ avec
    ce qu'il faut faire. Les QR codes d'abonnement des téléphones s'affichent dessous.
  - **Tester l'alarme sur les téléphones** envoie une vraie alerte [TEST] (FRIGO-TEST) qui monte jusqu'à N3.
    Appuyez sur « J'ai vu » sur un téléphone : le tableau de bord affiche qui a répondu et en combien de
    secondes, termine le test et l'inscrit au journal d'audit (preuve de test d'alarme pour l'audit).
  - **Telegram** : relier le compte Telegram de chaque personne en un scan, ou le délier (section 9).
  - **WhatsApp et appels** : relier le WhatsApp de chaque personne et régler l'appel d'alerte de N2 et N3, avec
    un essai dont le résultat s'affiche (section 10).

---

## 7. Rapports pour l'audit

Accessibles à tout utilisateur connecté ; chaque rapport généré est noté dans le journal d'audit
(qui, quand, quelle période, empreinte). Le journal lui-même est réservé au directeur, à la qualité, aux
auditeurs et à l'administrateur.

- **PDF** : bouton « Rapport PDF (30 jours) » du tableau de bord, ou, pour une autre période,
  **GET /api/v1/rapports/audit.pdf** avec `refrigerateur_id=1`, `debut` et `fin`
  (ex. `2026-11-01T00:00:00Z`, 30 derniers jours par défaut). Verdict CONFORME / NON CONFORME, courbe avec la
  bande 2–8 °C, statistiques, complétude, excursions avec ACK et messages, tickets et décisions sur les
  réactifs, trous de données. Son empreinte SHA-256 est écrite dans le journal : un PDF modifié se détecte.
  Exemple : `docs\exemple_rapport.pdf`.
- **CSV pour Excel** : **GET /api/v1/rapports/mesures.csv** (séparateur `;`, virgule décimale).
- **Journal d'audit** : **GET /api/v1/journal** ; vérification de la chaîne : **GET /api/v1/journal/verification**.
- **Étalonnage** : renseignez la sonde avec **PATCH /api/v1/admin/sondes/1** (`modele`, `certificat`,
  `date_etalonnage`, `echeance_etalonnage`) : ces informations figurent sur le rapport.

---

## 8. Sauvegardes

- Une **copie de la base est faite chaque jour** dans `donnees\sauvegardes` (30 copies gardées), même pendant
  que le serveur tourne. L'empreinte de chaque copie est écrite dans le journal d'audit.
- **Recommandé** : dans `.env`, mettez `DOSSIER_SAUVEGARDES` sur un dossier OneDrive ou Google Drive, pour
  avoir une copie hors du PC.
- **Restaurer** : arrêtez le serveur, remplacez `donnees\monitoring.db` par une copie (renommée
  `monitoring.db`), supprimez `monitoring.db-wal` et `monitoring.db-shm` s'ils existent, redémarrez.
- Gardez aussi une copie du dossier `donnees` entier (il contient la clé qui signe les liens d'ACK).

---

## 9. Telegram et e-mail (optionnels, gratuits)

Les **alertes sonnent uniquement sur ntfy** (sonnerie, escalade N1 → N2 → N3, bouton « J'ai vu »).
**Telegram sert à communiquer**, dans la conversation avec le bot. Chaque personne reliée :

- **discute avec l'équipe** : ce qu'elle écrit au bot (texte, photo, message vocal...) part chez toutes les autres
  personnes reliées, avec son nom (« 💬 Amina : ... ») ; 👍 sous le message = bien envoyé. Pour répondre à un
  collègue, glissez son message vers la droite (« Répondre ») : la réponse arrive « 💬 Youssef (à Amina) : ... » ;
- reçoit les **informations**, sans alarme : qui a pris l'alerte en charge et son message, le retour à la
  normale, le message de test de « Tout vérifier » ;
- après avoir appuyé sur **« J'ai vu »** dans ntfy, reçoit du bot la demande « FRIGO-01 · ticket T... : votre
  message » et **répond à cette demande** (le clavier s'ouvre déjà en mode réponse), de n'importe où : seule
  cette réponse-là va dans le ticket et chez les autres personnes prévenues. La discussion de l'équipe ne va
  jamais dans un ticket ;
- tape **/etat** pour voir la température de chaque réfrigérateur et les alertes en cours, avec un bouton
  « J'ai vu » si personne ne s'en occupe encore.

Le bot ne répond qu'aux personnes reliées, et seulement en conversation privée.

Mise en place (une seule fois, environ 5 minutes) :

1. Dans Telegram, écrivez à **@BotFather** → `/newbot` → choisissez un nom (ex. « Frigos Labo ») puis un
   identifiant qui finit par `bot` (ex. `FrigosLaboBot`) → copiez le **jeton** qu'il vous donne.
2. Ouvrez `.env` avec le Bloc-notes, trouvez la ligne `# TELEGRAM_JETON=...`, enlevez le `#` du début et
   collez le jeton : `TELEGRAM_JETON=123456789:AA...`. Enregistrez, puis redémarrez le serveur (Ctrl+C,
   puis `demarrer.bat`).
3. Tableau de bord → **Vérification du système** → bloc **Telegram** → **Relier** à côté de la personne. Elle
   scanne le QR code avec son téléphone (ou touche le lien), puis appuie sur **« Démarrer »** dans Telegram.
   Le bot lui répond « Compte relié » et le tableau de bord l'affiche (code valable 30 min).
4. **Tout vérifier** : la ligne « Telegram » doit être ✔, et le message de test arrive aussi dans Telegram.

> Option : `TELEGRAM_ALERTES_PERSONNELLES=oui` dans `.env` envoie *en plus* les alertes dans Telegram (avec un
> bouton « J'ai vu »). Par défaut c'est `non` : les alertes sonnent seulement sur ntfy.

**E-mail** : remplissez la partie SMTP de `.env` (avec Gmail : un « mot de passe d'application »), puis
mettez `"alertes_email": true` aux personnes concernées.

---

## 10. WhatsApp et appels d'alerte (optionnels, gratuits)

Deux services gratuits de **CallMeBot**, réglés personne par personne depuis le tableau de bord (rien à
mettre dans `.env`) :

- **WhatsApp** : chaque personne reliée reçoit sur son WhatsApp **les mêmes alertes et informations** que sur
  ntfy : alertes, rappels, prise en charge, retour à la normale, messages de test. On ne peut pas y répondre :
  « J'ai vu » se fait sur ntfy (ou avec le lien du message, depuis le Wi-Fi du labo), et la discussion de
  l'équipe reste sur Telegram. Ce n'est pas un groupe : un programme gratuit ne peut pas écrire dans un groupe
  WhatsApp. Chaque personne reçoit les messages dans sa conversation avec CallMeBot.
- **Appel d'alerte** : quand une alerte monte jusqu'au **superviseur (N2)** puis au **directeur (N3)** sans que
  personne n'ait fait l'ACK, leur téléphone **sonne dans Telegram** et une voix lit l'alerte deux fois
  (« ALERTE niveau 2, frigo 1 : 9,6 degrés… »). Appel manqué : le texte arrive en message Telegram. Même chose
  pour le capteur muet, l'alerte des 8 h et l'état critique, tant que personne n'a fait l'ACK. Le technicien
  (N1) n'est pas appelé : il a déjà la sonnerie de ntfy.

Captures : `docs\whatsapp_et_appels.png` (bloc réglé) et `docs\whatsapp_relier.png` (relier une personne).

**Relier WhatsApp** (2 minutes, avec le téléphone de la personne) :

1. Tableau de bord → **Vérification du système** → bloc **WhatsApp et appels** → **Relier** à côté de la personne.
2. Elle scanne le QR code avec son téléphone : WhatsApp s'ouvre sur CallMeBot (+34 621 062 163) avec le
   message « I allow callmebot to send me messages » déjà écrit. Elle l'envoie.
3. CallMeBot lui répond, en général en moins de 2 minutes : « API Activated for your phone number. Your APIKEY
   is 123456 ». Sans réponse au bout de 2 minutes, voir « Si CallMeBot ne répond pas » plus bas.
4. Saisissez son numéro (06 12 34 56 78 devient +212612345678) et la clé, puis **Enregistrer et envoyer un
   essai**. La page affiche « ✔ CallMeBot a accepté l'essai » et le message arrive sur son WhatsApp.

**Régler l'appel d'alerte** (N2 et N3) :

1. Sur son téléphone, dans Telegram, la personne ouvre **@CallMeBot_txtbot** (QR code du bloc, bouton
   **Régler**) et appuie sur **Démarrer**. Cela autorise CallMeBot à l'appeler, une fois pour toutes.
2. Saisissez son nom d'utilisateur Telegram (@nom, visible dans Telegram → Paramètres) ou, à défaut, son
   numéro, puis **Enregistrer et appeler pour essayer** : son téléphone doit sonner dans Telegram.

« Tout vérifier » affiche les lignes **WhatsApp** et **Appels d'alerte** (⚠ tant que N2 ou N3 n'a pas
d'appel réglé). **Essai**, **Appel d'essai**, **Délier** et **Retirer** restent disponibles dans le bloc.

À savoir :

- **ntfy reste l'alarme principale.** CallMeBot est un service gratuit sans garantie : les appels passent par
  une file partagée entre tous ses utilisateurs et peuvent arriver avec quelques minutes de retard.
- Le texte des alertes passe par CallMeBot. Il ne contient que le nom du réfrigérateur, la température, la
  durée et le numéro de ticket.
- La version gratuite est prévue pour un usage personnel : chaque personne active elle-même son propre numéro.
  Pour un service professionnel garanti, il faut l'API officielle WhatsApp Business (payante, par message).
- Les messages partent un par un, toutes les 5 secondes (CallMeBot refuse les rafales) : avec 3 personnes, le
  dernier WhatsApp part une dizaine de secondes après le premier.
- **Si CallMeBot ne répond pas** au message d'activation : CallMeBot change parfois de numéro WhatsApp, et
  l'ancien numéro ne répond plus (en novembre 2026, +34 621 371 153 a été remplacé par +34 621 062 163).
  1. Ouvrez https://www.callmebot.com/blog/free-api-whatsapp-messages/ et regardez le numéro de l'étape 1.
  2. S'il est différent de celui du bloc « WhatsApp et appels », écrivez-le dans `.env` :
     `CALLMEBOT_WHATSAPP=+34 ...`, puis redémarrez le serveur : le QR code pointe alors vers le bon numéro.
  3. La personne enregistre ce numéro dans les contacts de son téléphone et lui envoie le message
     d'activation depuis WhatsApp sur le téléphone.
  4. Toujours rien au bout de 2 minutes : réessayez 24 h plus tard (consigne de CallMeBot). Les clés déjà
     reçues restent valables : rien à changer pour les personnes déjà reliées.

---

## 11. Avant la mise en service réelle

1. **Nouveau jeton pour le capteur** (le serveur le rappelle au démarrage tant que le jeton de test est
   utilisé) : **POST /api/v1/admin/sondes/1/nouveau-jeton**, copiez le jeton dans `JETON_CAPTEUR` de
   `config.h`, mettez `MODE_TEST 0` (un relevé toutes les 20 min) et reflashez le capteur une fois.
2. **Sonde** : le DHT11 du kit sert aux essais (précision ±2 °C). Pour l'accréditation, il faut une sonde
   étalonnée avec certificat. Le plus simple est de brancher le serveur sur vos capteurs existants
   (voir section 14).
3. **Plage** : si vous avez mis une plage d'essai (bureau), remettez 2–8 °C quand la sonde est au frigo.
4. Dans le tableau de bord : **Tout vérifier** (aucun ✘), puis **Tester l'alarme sur les téléphones**
   (prévenez l'équipe avant), et vérifiez la sonnerie de chaque téléphone écran verrouillé.

---

## 12. Dépannage

| Symptôme | Que faire |
|---|---|
| Le capteur affiche « Jeton refusé » (401/403) | `JETON_CAPTEUR` (config.h) doit être identique au jeton de la sonde |
| Le capteur n'arrive pas à envoyer | Pare-feu Windows (autoriser Python, réseaux privés) ; adresse IP du PC changée |
| Rien n'arrive sur un téléphone | Test (section 2) ; sujet ntfy identique des deux côtés ; batterie non restreinte ; **GET /api/v1/admin/notifications** montre l'état et l'erreur de chaque envoi |
| L'alarme sonne sur le PC mais pas sur le téléphone ; les messages n'apparaissent que dans l'application ntfy | Côté téléphone : mode silencieux à couper, notifications de ntfy autorisées (flottantes et écran de verrouillage), Xiaomi : démarrage automatique et batterie sans restriction (section 3). Testez écran verrouillé, application ntfy fermée |
| Des rappels manquent sur le téléphone | « Tout vérifier » → **Envois des dernières 24 h**. Si ntfy.sh a refusé (code 429), c'est sa limite gratuite (250 messages par jour, pas de rafales) : normal pendant des essais en MODE_TEST ; le message suivant porte toujours l'état le plus récent |
| « J'ai vu » ne fait rien | **GET /api/v1/sante** : `relais_ack_ntfy.connecte` doit être `true` (le PC doit avoir Internet) |
| Rien n'arrive sur WhatsApp | Bloc « WhatsApp et appels » → **Essai**. ✘ « APIKey is invalid » : clé ou numéro faux, **Délier** puis **Relier**. ✔ mais rien sur le téléphone : vérifiez le numéro (+212...). CallMeBot ne répond pas au message d'activation : vérifiez son numéro actuel (section 10, « Si CallMeBot ne répond pas ») |
| Le téléphone ne sonne pas pour l'appel d'alerte | **Appel d'essai**. ✘ « not authorized » : la personne doit envoyer /start à @CallMeBot_txtbot dans Telegram. ✔ mais pas de sonnerie : dans Telegram → Paramètres → Confidentialité → Appels, autorisez « Tout le monde » ; l'appel peut aussi tarder quelques minutes |
| Le bot Telegram ne répond pas | « Tout vérifier » → ligne **Telegram**. ✘ « n'arrive pas à joindre le bot » : jeton faux (`TELEGRAM_JETON`) ou PC sans Internet. Le bot ne répond qu'aux personnes reliées (bloc Telegram du tableau de bord), en conversation privée |
| Heures décalées d'une heure | Mettre à jour les fuseaux : `.venv\Scripts\python -m pip install -U tzdata` |
| Le PDF montre des « trous de données » | Capteur éteint, Wi-Fi coupé ou serveur arrêté pendant cette période |

**GET /api/v1/sante** résume l'état : dernière supervision, dernière sauvegarde, relais des ACK.

---

## 13. Mettre à jour le serveur

1. **Ctrl+C** dans la fenêtre du serveur.
2. Extrayez le nouveau zip au même endroit (`C:\monitoring`) et acceptez de **remplacer les fichiers**.
   Le dossier `donnees` (base, sauvegardes, clés) et le fichier `.env` ne sont pas dans le zip : ils sont gardés.
3. Double-cliquez sur `demarrer.bat`. **GET /api/v1/sante** affiche le numéro de version.

- **1.6.1** : nouveau numéro WhatsApp de CallMeBot (+34 621 062 163, l'ancien ne répond plus) ; marche à
  suivre quand CallMeBot ne répond pas ; fichier `CLAUDE.md` pour continuer le projet avec Claude Code.
- **1.6.0** : **WhatsApp** (gratuit, CallMeBot) : chaque personne reliée reçoit les alertes et les
  informations sur son WhatsApp. **Appels d'alerte** : le superviseur (N2) et le directeur (N3) sont appelés
  sur Telegram quand l'alerte monte jusqu'à eux sans ACK. Les deux se règlent depuis le tableau de bord (bloc
  « WhatsApp et appels »), avec un essai dont le résultat s'affiche (section 10).
- **1.5.0** : nouveau tableau de bord : pour chaque réfrigérateur, une carte Température, une carte Humidité
  (valeur, « il y a ... », bouton « Voir graphe ») et une carte Incident ; les graphes s'ouvrent par ces boutons.
  Page **Archives des incidents** (ID, dates, durée, compteur d'alertes, température max, état) avec les
  rapports. Telegram : **discussion de l'équipe** dans le bot (texte, photo, vocal) ; seule la réponse à la
  demande du bot après « J'ai vu » va dans le ticket (avant, un simple « Salam » pouvait y être enregistré).
- **1.4.0** : courbes de température (avec la plage autorisée, en rouge hors plage) et d'humidité dans le tableau
  de bord, sur 6 h, 24 h, 7 jours ou 30 jours, lecture de chaque relevé au survol.
- **1.3.1** : « Tickets en cours » est remplacé par l'**historique des alertes** : ID, date de début, date de
  fin, durée (j h min s), compteur d'alertes, température max et état ; une ligne ouvre son ticket.
- **1.3.0** : Telegram redevient une **conversation privée avec le bot** : chaque personne reliée y reçoit les
  informations (prise en charge, messages des collègues, retour à la normale) ; après « J'ai vu » sur ntfy, le
  bot lui demande son message, qu'elle écrit de n'importe où ; /etat donne les températures. Les alertes sonnent
  uniquement sur ntfy. Comptes reliés en un scan depuis le tableau de bord. Le groupe de la 1.2 est retiré : si
  vous aviez ajouté le bot à un groupe, retirez-le du groupe.
- **1.2.1** : sur chaque carte, l'âge de la dernière valeur (« il y a 2 min »), en orange quand le relevé est
  en retard, en rouge quand le capteur est muet.
- **1.2.0** (remplacé par la 1.3.0) : Telegram devenait le groupe de l'équipe, avec les informations
  publiées dans le groupe.
- **1.1.2** : le message écrit par celui qui fait l'ACK arrive aussi chez les autres personnes prévenues
  (en priorité basse, sans sonnerie).
- **1.1.1** : un message refusé par ntfy (limite gratuite) garde sa cause, et « Tout vérifier » fait le bilan
  des envois des dernières 24 h (envoyés, refusés, remplacés, en échec).
- **1.1.0** : vérification complète en un clic, test d'alarme avec les téléphones (inscrit au journal),
  QR codes d'abonnement ntfy, fenêtre de ticket et boutons de rapports dans le tableau de bord.
- **1.0.1** : la température « extrême » d'une excursion reste juste même si la plage a été modifiée
  pendant l'excursion.

---

## 14. Et ensuite

- **Brancher vos capteurs existants** (ceux qui écrivent toutes les 20 min dans votre base) : il me faut le
  type de base (MySQL, SQL Server, PostgreSQL...) et le nom des colonnes de la table des relevés.
- **Mise en ligne avec HTTPS** (accès au tableau de bord depuis l'extérieur), par exemple avec Cloudflare
  Tunnel (gratuit) depuis ce même PC.
- **Comptes depuis le tableau de bord** (création des utilisateurs, aujourd'hui dans /docs).
- **Groupe WhatsApp** de l'équipe : possible seulement avec l'API officielle WhatsApp Business (payante,
  8 personnes au plus par groupe). La discussion de l'équipe reste en attendant dans le bot Telegram.
- Suppression de données par le directeur (avec export et trace), double authentification, plusieurs
  sondes par réfrigérateur, rapport mensuel automatique avec validation.

Lancer les tests automatiques : `.venv\Scripts\python -m pip install pytest` puis `.venv\Scripts\python -m pytest`.
