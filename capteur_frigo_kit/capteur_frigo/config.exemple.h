// config.exemple.h — modèle : copiez ce fichier en « config.h » et remplissez le Wi-Fi (config.h n'est pas dans Git).
#pragma once

// ---- Wi-Fi ----
// L'ESP8266 ne capte que le Wi-Fi 2,4 GHz (pas le 5 GHz).
#define WIFI_SSID          "NOM_DU_WIFI_2_4GHZ"
#define WIFI_MOT_DE_PASSE  "MOT_DE_PASSE_WIFI"

// ---- Serveur qui reçoit les mesures ----
// Test  : l'adresse affichée par serveur_test.py à son démarrage, par exemple
//         "http://192.168.1.50:8080/api/v1/mesures"
// Final : l'adresse du serveur en ligne, par exemple
//         "https://monitoring.mon-labo.ma/api/v1/mesures"
// #define SERVEUR_URL        "http://10.9.9.24:8080/api/v1/mesures"
#define SERVEUR_URL        "https://yassine991.pythonanywhere.com/api/v1/mesures"

// TP Django en ligne : "https://yassine991.pythonanywhere.com/api/post"
#define JETON_CAPTEUR      "jeton-test-frigo01"   // le même que JETON dans serveur_test.py

// ---- Identité du capteur ----
#define DEVICE_ID          "LAB1-FRIGO01-T1"      // site, réfrigérateur, sonde
#define NOM_HOTE           "lab1-frigo01"         // http://lab1-frigo01.local/mesure

// ---- Capteur ----
#define BROCHE_DHT         D5                     // fil DATA du module DHT11
#define TYPE_DHT           DHT11                  // DHT22 si vous changez de capteur

// ---- Rythme des mesures ----
// 1 = mode test : une mesure toutes les 30 s, pour voir les résultats tout de suite.
// 0 = mode normal : une mesure toutes les 20 min, comme prévu dans le cahier des charges.
//     À mettre avant d'installer le capteur sur le réfrigérateur : le serveur compte
//     les relevés (N2 au 4e, N3 au 7e), donc le rythme doit être le bon.
#define MODE_TEST          1
// #define MODE_TEST          0  pour les 20min

// ---- HTTPS (serveur en ligne) ----
// 1 = le capteur vérifie le certificat du serveur avec les racines de certificat.h (recommandé).
// 0 = connexion chiffrée sans vérification du serveur : seulement pour un essai rapide.
#define VERIFIER_CERTIFICAT 1
