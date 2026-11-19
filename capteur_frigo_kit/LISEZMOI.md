# Kit capteur : NodeMCU ESP8266 + DHT11

Le capteur lit la température et l'humidité, les met en JSON au format du cahier des charges (section 5) et les envoie au serveur en HTTP. Il garde en mémoire les mesures qu'il n'a pas pu envoyer et les renvoie plus tard, avec leur heure d'origine. La dernière mesure se lit aussi en JSON dans un navigateur.

| Fichier | Rôle |
| --- | --- |
| `capteur_frigo/capteur_frigo.ino` | Programme du capteur, à ouvrir dans l'Arduino IDE |
| `capteur_frigo/config.h` | Les réglages à modifier : Wi-Fi, serveur, mode test |
| `capteur_frigo/mesure.h` | Format JSON, heure, file d'attente des mesures |
| `capteur_frigo/certificat.h` | Certificats racines pour le HTTPS (serveur en ligne) |
| `serveur_test/serveur_test.py` | Serveur de test pour le PC (Python 3, rien à installer) |

## 1. Câblage

Carte débranchée de l'USB, avec 3 fils Dupont femelle-mâle : le côté femelle sur la broche du module, le côté mâle dans un trou libre de la **même colonne** que la broche de la NodeMCU (même numéro, même moitié du breadboard).

| Module DHT11 | NodeMCU |
| --- | --- |
| GND | GND |
| DAT | D5 |
| VCC | 3V3 |

- Sur la rangée du haut de la NodeMCU, **3V3, GND et D5 sont côte à côte**.
- N'utilise pas VIN (5 V) : le fil DAT serait alors à 5 V, trop pour l'ESP8266.
- Le module contient déjà sa résistance de tirage : rien à ajouter.

## 2. Préparer l'Arduino IDE

1. **Fichier > Préférences**, champ « URL du gestionnaire de cartes supplémentaires » : `https://arduino.esp8266.com/stable/package_esp8266com_index.json`
2. **Outils > Carte > Gestionnaire de carte** : chercher « esp8266 » et installer *esp8266 by ESP8266 Community* (programme vérifié avec la version 3.1.2).
3. **Outils > Gérer les bibliothèques** : installer *DHT sensor library* d'Adafruit et accepter « Tout installer » (elle ajoute *Adafruit Unified Sensor*).
4. **Outils > Carte** : *NodeMCU 1.0 (ESP-12E Module)*. Garde les options par défaut, en particulier *Flash Size : 4MB (FS:2MB OTA:~1019KB)* : le capteur y range le numéro de ses mesures.
5. Branche la carte en USB, puis **Outils > Port** : le port COM de la carte (puce CP2102). S'il n'apparaît pas : essaie un autre câble (certains ne font que charger) ou installe le pilote *CP210x* de Silicon Labs.

## 3. Lancer le serveur de test sur le PC

Le PC et la carte doivent être sur le **même Wi-Fi**. Dans le dossier `serveur_test` :

```
python serveur_test.py
```

(Sous Windows, `py serveur_test.py` marche aussi. Il faut Python 3.8 ou plus récent, depuis python.org.)

Le serveur affiche la ligne à recopier dans `config.h`, par exemple :

```
Dans config.h  : #define SERVEUR_URL   "http://192.168.1.50:8080/api/v1/mesures"
```

Si Windows demande l'accès au réseau pour Python, clique sur **Autoriser** (réseau privé). La page `http://localhost:8080/` montre les mesures reçues, et chaque mesure est ajoutée à `mesures.csv` (s'ouvre dans Excel).

## 4. Régler `config.h`

| Réglage | À mettre |
| --- | --- |
| `WIFI_SSID`, `WIFI_MOT_DE_PASSE` | Ton Wi-Fi, en **2,4 GHz** (l'ESP8266 ne voit pas le 5 GHz) |
| `SERVEUR_URL` | La ligne affichée par le serveur de test |
| `JETON_CAPTEUR` | Le même que `JETON` dans `serveur_test.py` (déjà identiques) |
| `MODE_TEST` | `1` sur le bureau (1 mesure / 30 s), `0` sur le réfrigérateur (1 mesure / 20 min) |

## 5. Téléverser et vérifier

Ouvre `capteur_frigo.ino`, clique sur **Téléverser**, puis ouvre **Outils > Moniteur série** à **115200 bauds**. Tu dois voir :

```
=== Capteur frigo, firmware 1.0.0 ===
Identifiant : LAB1-FRIGO01-T1
Serveur     : http://192.168.1.50:8080/api/v1/mesures
Mesure      : toutes les 30 s
!!! MODE TEST : mettre MODE_TEST à 0 dans config.h avant d'installer le capteur.
[SEQ] Dernière mesure numérotée : 0
[WIFI] Connexion à « MonWifi »......
[WIFI] Connecté (signal -58 dBm). Dernière mesure en JSON : http://192.168.1.23/mesure
[WIFI] Aussi joignable par son nom : http://lab1-frigo01.local/mesure
[HEURE] Horloge réglée par Internet : 2026-10-30T09:15:02Z (UTC)
[MESURE] n°1 : 23.00 °C, 45 % d'humidité (en attente d'envoi : 1)
[ENVOI] {"device_id":"LAB1-FRIGO01-T1","seq":1,"ts":"2026-10-30T09:15:05Z","temperature_c":23.00,"humidity_pct":45.0,"rssi_dbm":-58,"fw":"1.0.0"}
[ENVOI] Mesure n°1 reçue par le serveur (code 201).
```

Dans la fenêtre du serveur, une ligne apparaît à chaque mesure. La petite LED bleue de la carte clignote une fois par envoi réussi, et trois fois si le capteur ne répond pas.

**Normal sur un bureau :** à 20–25 °C, chaque mesure est « HORS PLAGE » (au-dessus de 8 °C) et le compteur monte. Pour voir « NORMAL », place le module DHT11 au réfrigérateur dans un sachet, fils passés sous le joint de la porte, et laisse-le se stabiliser une quinzaine de minutes.

### Lire la mesure en JSON dans un navigateur

Depuis un PC ou un téléphone sur le même Wi-Fi :

| Adresse | Réponse |
| --- | --- |
| `http://<IP du capteur>/mesure` | La dernière mesure, au même format JSON que l'envoi |
| `http://<IP du capteur>/etat` | Wi-Fi, heure, mesures en attente, dernier code d'envoi, erreurs du capteur |

L'IP est affichée dans le moniteur série. Le nom `http://lab1-frigo01.local/mesure` marche aussi sur la plupart des PC et téléphones récents.

## 6. Tester la règle d'alerte sans attendre

Le serveur garde le compteur du cahier des charges : +1 par relevé hors de 2–8 °C, N2 au 4e, N3 au 7e, retour à 0 au premier relevé normal. Pour le voir sans chauffer ni refroidir le capteur, ouvre une **deuxième fenêtre** pendant que le serveur tourne :

```
python serveur_test.py simuler 9.5 7     (7 relevés à 9,5 °C : compteur 1 à 7, niveau N3)
python serveur_test.py simuler 5         (retour à la normale : compteur à 0)
```

Ces relevés vont sur un réfrigérateur virtuel, `LAB1-FRIGO-TEST-T1`, et sont marqués `simulee` dans `mesures.csv`. C'est un outil de test : il affiche les niveaux mais n'envoie aucune notification et ne gère pas l'ACK.

## 7. Avant d'installer sur le réfrigérateur

- **`MODE_TEST` à `0`** : le serveur compte les relevés (N2 au 4e, N3 au 7e), donc il faut le vrai rythme de 20 min.
- **La carte reste dehors.** La caisse métallique du réfrigérateur arrête presque tout le Wi-Fi, et l'air froid et humide peut faire de la condensation sur la carte. Seul le capteur entre, par un câble fin sous le joint de la porte.
- **Le DHT11 sert à tester la chaîne, pas à l'accréditation.** Sa précision est de ±2 °C, avec une plage de 0 à 50 °C ; le cahier des charges vise ±0,5 °C avec une sonde étalonnée. Pour l'installation réelle, prends une sonde étanche DS18B20 (±0,5 °C) placée dans un flacon de glycol, ou un SHT31. Dans le programme, seule la partie lecture change (l'objet `dht` et la fonction `lireCapteur()`) ; une sonde sans humidité, comme la DS18B20, renvoie `NAN` pour l'humidité et le JSON envoie alors `"humidity_pct":null`.
- **Serveur en ligne (HTTPS)** : mets `SERVEUR_URL` en `https://...`, garde `VERIFIER_CERTIFICAT` à `1`. `certificat.h` contient les racines de Let's Encrypt (ISRG Root X1 et X2) ; si le serveur utilise un autre certificat, remplace-les par sa racine.
- **Un jeton différent par capteur** dans `JETON_CAPTEUR`, à garder secret.

## 8. Dépannage

| Ce que tu vois | Cause probable | Solution |
| --- | --- | --- |
| Aucun port COM | Câble de charge seule, ou pilote absent | Autre câble USB ; pilote CP210x |
| Les points `.....` continuent, pas de « Connecté » | Mauvais nom ou mot de passe Wi-Fi, ou réseau 5 GHz | Vérifier `config.h` ; utiliser le 2,4 GHz |
| `[CAPTEUR] Lecture impossible` | Fil mal branché | GND sur GND, DAT sur D5, VCC sur 3V3 |
| `[ENVOI] Échec : connection failed` | Serveur arrêté, mauvaise IP, pare-feu, ou PC sur un autre Wi-Fi | Relancer le serveur, recopier son adresse, autoriser Python dans le pare-feu |
| `[ENVOI] Jeton refusé` | Jetons différents | Même valeur dans `config.h` et `serveur_test.py` |
| `[ENVOI] Erreur HTTPS` | Certificat du serveur non reconnu | Mettre la racine du serveur dans `certificat.h` |
| Écart de 1 à 2 °C avec un thermomètre | Précision du DHT11 | Normal pour ce capteur (voir section 7) |

Sources : [Let's Encrypt, changements de 2026](https://community.letsencrypt.org/t/upcoming-changes-to-let-s-encrypt-certificates/243873) · [cœur ESP8266 pour Arduino](https://github.com/esp8266/Arduino)
