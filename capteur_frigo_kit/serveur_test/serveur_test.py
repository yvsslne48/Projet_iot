#!/usr/bin/env python3
"""
serveur_test.py : petit serveur de test qui reçoit les mesures du capteur (Python 3.8+, rien à installer).

Démarrer le serveur (laisser la fenêtre ouverte) :
    python serveur_test.py

Envoyer des mesures simulées, depuis une deuxième fenêtre (réfrigérateur virtuel LAB1-FRIGO-TEST-T1) :
    python serveur_test.py simuler 9.5 7      -> 7 relevés à 9,5 °C : le compteur monte jusqu'à N3
    python serveur_test.py simuler 5          -> 1 relevé à 5 °C : retour à la normale, compteur à 0

Ce que fait le serveur :
    POST /api/v1/mesures   reçoit une mesure (JSON + en-tête « Authorization: Bearer <jeton> »)
                           201 = enregistrée, 200 = déjà reçue (doublon), 400 = refusée, 401 = mauvais jeton
    GET  /api/v1/mesures   renvoie les dernières mesures en JSON (?n=20)
    GET  /                 page web avec les dernières mesures (se rafraîchit toute seule)
Les mesures sont ajoutées à mesures.csv, à côté de ce fichier (séparateur « ; », s'ouvre dans Excel).

C'est un outil de test : le compteur et les niveaux N1/N2/N3 sont affichés pour vérifier la règle
du cahier des charges, mais aucune notification n'est envoyée et l'ACK n'est pas géré.
"""

import argparse
import csv
import json
import math
import re
import socket
import sys
import threading
import time
from collections import deque
from datetime import datetime, timedelta, timezone
from html import escape
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib import error, request
from urllib.parse import parse_qs, urlparse

PORT = 8080
JETON = "jeton-test-frigo01"  # le même que JETON_CAPTEUR dans config.h
FICHIER_CSV = Path(__file__).resolve().with_name("mesures.csv")

T_MIN, T_MAX = 2.0, 8.0  # plage normale, bornes incluses
VIGILANCE_BAS, VIGILANCE_HAUT = 2.5, 7.5  # pré-alerte
SEUIL_N2, SEUIL_N3 = 4, 7  # relevés hors plage consécutifs
DELAI_DIFFERE = timedelta(minutes=5)  # au-delà, la mesure est notée « reçue en différé »

COLONNES = ["ts_reception", "device_id", "seq", "ts_mesure", "temperature_c", "humidity_pct",
            "rssi_dbm", "fw", "source", "etat", "compteur", "niveau", "differee"]
RE_ID = re.compile(r"^[A-Za-z0-9_-]{1,64}$")
SOURCES = ("capteur", "simulee", "manuelle")


# ---------- Validation d'une mesure ----------

def est_nombre(v):
    return isinstance(v, (int, float)) and not isinstance(v, bool) and math.isfinite(v)


def lire_heure(valeur):
    if not isinstance(valeur, str):
        raise ValueError("ts manquant : une date ISO 8601 est attendue, ex. 2026-10-30T12:40:00Z")
    texte = valeur.strip()
    if texte.endswith("Z"):
        texte = texte[:-1] + "+00:00"
    try:
        date = datetime.fromisoformat(texte)
    except ValueError:
        raise ValueError(f"ts illisible : « {valeur} » (attendu : 2026-10-30T12:40:00Z)") from None
    if date.tzinfo is None:
        raise ValueError("ts doit indiquer le fuseau horaire (Z pour UTC)")
    return date.astimezone(timezone.utc)


def valider(d):
    """Vérifie le JSON reçu (contrat du cahier des charges, section 5) et le normalise."""
    if not isinstance(d, dict):
        raise ValueError("le corps doit être un objet JSON")
    device = d.get("device_id")
    if not isinstance(device, str) or not RE_ID.match(device):
        raise ValueError("device_id manquant ou invalide (lettres, chiffres, - et _)")
    seq = d.get("seq")
    if not isinstance(seq, int) or isinstance(seq, bool) or seq < 0:
        raise ValueError("seq doit être un entier positif")
    ts = lire_heure(d.get("ts"))
    if ts > datetime.now(timezone.utc) + timedelta(minutes=10):
        raise ValueError("ts est dans le futur : l'horloge du capteur est-elle réglée ?")
    temp = d.get("temperature_c")
    if not est_nombre(temp) or not -50 <= temp <= 100:
        raise ValueError("temperature_c manquante ou invalide")
    hum = d.get("humidity_pct")
    if hum is not None and (not est_nombre(hum) or not 0 <= hum <= 100):
        raise ValueError("humidity_pct invalide (0 à 100)")
    rssi = d.get("rssi_dbm")
    if rssi is not None and (not isinstance(rssi, int) or isinstance(rssi, bool)):
        raise ValueError("rssi_dbm doit être un entier")
    fw = d.get("fw")
    if fw is not None and not isinstance(fw, str):
        raise ValueError("fw doit être un texte")
    source = d.get("source", "capteur")
    if source not in SOURCES:
        raise ValueError("source doit valoir capteur, simulee ou manuelle")
    return {"device_id": device, "seq": seq, "ts": ts, "temperature_c": float(temp),
            "humidity_pct": None if hum is None else float(hum), "rssi_dbm": rssi,
            "fw": fw or "", "source": source}


# ---------- Règle d'alerte (affichage seulement) ----------

def classer(temp):
    if temp < T_MIN or temp > T_MAX:
        return "HORS PLAGE"
    if temp < VIGILANCE_BAS or temp > VIGILANCE_HAUT:
        return "VIGILANCE"
    return "NORMAL"


def niveau(compteur):
    if compteur >= SEUIL_N3:
        return "N3"
    if compteur >= SEUIL_N2:
        return "N2"
    return "N1" if compteur >= 1 else ""


def iso(date):
    return date.strftime("%Y-%m-%dT%H:%M:%SZ")


def heure_locale(texte_iso):
    try:
        return lire_heure(texte_iso).astimezone().strftime("%d/%m %H:%M:%S")
    except ValueError:
        return texte_iso


# ---------- Stockage ----------

class Registre:
    """Mesures reçues : fichier CSV + mémoire, protégé par un verrou (requêtes simultanées)."""

    def __init__(self, fichier):
        self.fichier = fichier
        self.verrou = threading.Lock()
        self.cles = set()  # (device_id, seq, ts) déjà reçus : sert à repérer les doublons
        self.compteurs = {}  # device_id -> relevés hors plage consécutifs
        self.recentes = deque(maxlen=500)
        if fichier.exists():
            with fichier.open(newline="", encoding="utf-8-sig") as f:
                for ligne in csv.DictReader(f, delimiter=";"):
                    self.cles.add((ligne["device_id"], ligne["seq"], ligne["ts_mesure"]))
                    self.compteurs[ligne["device_id"]] = int(ligne["compteur"] or 0)
                    self.recentes.append(ligne)

    def enregistrer(self, m):
        """Retourne la ligne enregistrée, ou None si la mesure avait déjà été reçue."""
        cle = (m["device_id"], str(m["seq"]), iso(m["ts"]))
        maintenant = datetime.now(timezone.utc)
        with self.verrou:
            if cle in self.cles:
                return None
            etat = classer(m["temperature_c"])
            compteur = self.compteurs.get(m["device_id"], 0) + 1 if etat == "HORS PLAGE" else 0
            ligne = {
                "ts_reception": iso(maintenant),
                "device_id": m["device_id"],
                "seq": str(m["seq"]),
                "ts_mesure": iso(m["ts"]),
                "temperature_c": f"{m['temperature_c']:.2f}",
                "humidity_pct": "" if m["humidity_pct"] is None else f"{m['humidity_pct']:.1f}",
                "rssi_dbm": "" if m["rssi_dbm"] is None else str(m["rssi_dbm"]),
                "fw": m["fw"],
                "source": m["source"],
                "etat": etat,
                "compteur": str(compteur),
                "niveau": niveau(compteur),
                "differee": "oui" if maintenant - m["ts"] > DELAI_DIFFERE else "non",
            }
            nouveau = not self.fichier.exists()
            # Le BOM (utf-8-sig) n'est écrit qu'une fois, à la création : Excel affiche alors bien les accents.
            with self.fichier.open("a", newline="", encoding="utf-8-sig" if nouveau else "utf-8") as f:
                ecrivain = csv.DictWriter(f, fieldnames=COLONNES, delimiter=";")
                if nouveau:
                    ecrivain.writeheader()
                ecrivain.writerow(ligne)
            self.cles.add(cle)
            self.compteurs[m["device_id"]] = compteur
            self.recentes.append(ligne)
            return ligne

    def dernieres(self, n):
        with self.verrou:
            return list(self.recentes)[-n:][::-1]


def ligne_vers_json(ligne):
    def nombre(texte, type_):
        return type_(texte) if texte not in ("", None) else None
    return {
        "ts_reception": ligne["ts_reception"], "device_id": ligne["device_id"],
        "seq": nombre(ligne["seq"], int), "ts": ligne["ts_mesure"],
        "temperature_c": nombre(ligne["temperature_c"], float),
        "humidity_pct": nombre(ligne["humidity_pct"], float),
        "rssi_dbm": nombre(ligne["rssi_dbm"], int), "fw": ligne["fw"], "source": ligne["source"],
        "etat": ligne["etat"], "compteur": nombre(ligne["compteur"], int),
        "niveau": ligne["niveau"], "differee": ligne["differee"] == "oui",
    }


def afficher(ligne):
    hum = f"{float(ligne['humidity_pct']):3.0f} %" if ligne["humidity_pct"] else "  - %"
    texte = (f"[{datetime.now().strftime('%H:%M:%S')}] {ligne['device_id']}  n°{ligne['seq']:<6} "
             f"{float(ligne['temperature_c']):6.2f} °C  {hum}  {ligne['etat']}")
    compteur = int(ligne["compteur"])
    if compteur:
        texte += f"  compteur {compteur}, niveau {ligne['niveau']}"
        if compteur in (1, SEUIL_N2, SEUIL_N3):
            texte += f" (le cahier des charges prévient {ligne['niveau']} ici, s'il n'y a pas d'ACK)"
    if ligne["source"] != "capteur":
        texte += f"  [{ligne['source'].upper()}]"
    if ligne["differee"] == "oui":
        texte += "  (reçue en différé)"
    print(texte)


# ---------- Serveur HTTP ----------

COULEURS = {"NORMAL": "#1a7f37", "VIGILANCE": "#9a6700", "HORS PLAGE": "#cf222e"}


def page_html(lignes):
    rangs = []
    for r in lignes:
        hum = f"{float(r['humidity_pct']):.0f} %" if r["humidity_pct"] else "-"
        couleur = COULEURS.get(r["etat"], "#57606a")
        rangs.append(
            f"<tr><td>{escape(heure_locale(r['ts_reception']))}</td><td>{escape(r['device_id'])}</td>"
            f"<td>{escape(r['seq'])}</td><td>{escape(heure_locale(r['ts_mesure']))}</td>"
            f"<td class='n'>{float(r['temperature_c']):.2f} °C</td><td class='n'>{hum}</td>"
            f"<td><b style='color:{couleur}'>{escape(r['etat'])}</b></td>"
            f"<td class='n'>{escape(r['compteur'])}</td><td>{escape(r['niveau'])}</td>"
            f"<td>{escape(r['source'])}{' · différée' if r['differee'] == 'oui' else ''}</td></tr>")
    corps = "".join(rangs) or "<tr><td colspan='10'>Aucune mesure reçue pour l'instant.</td></tr>"
    return f"""<!doctype html><html lang="fr"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1"><meta http-equiv="refresh" content="15">
<title>Mesures reçues</title><style>
body{{font-family:system-ui,sans-serif;margin:16px;color:#1f2328;background:#fff}}
h1{{font-size:20px}} p{{color:#57606a}} table{{border-collapse:collapse;width:100%;font-size:14px}}
th,td{{border-bottom:1px solid #d0d7de;padding:6px 8px;text-align:left;white-space:nowrap}}
th{{background:#f6f8fa}} td.n{{text-align:right;font-variant-numeric:tabular-nums}}
div{{overflow-x:auto}}</style></head><body>
<h1>Mesures reçues par le serveur de test</h1>
<p>Plage normale {T_MIN:g} à {T_MAX:g} °C · vigilance sous {VIGILANCE_BAS:g} ou au-dessus de {VIGILANCE_HAUT:g} °C ·
N2 au {SEUIL_N2}e relevé hors plage, N3 au {SEUIL_N3}e · page rafraîchie toutes les 15 s · heures locales du PC</p>
<div><table><tr><th>Reçue</th><th>Capteur</th><th>N°</th><th>Mesurée</th><th>Température</th>
<th>Humidité</th><th>État</th><th>Compteur</th><th>Niveau</th><th>Source</th></tr>{corps}</table></div>
</body></html>"""


class Gestionnaire(BaseHTTPRequestHandler):
    server_version = "ServeurTestLabo/1.0"

    def log_message(self, *args):
        pass  # chaque mesure est déjà affichée sur une ligne lisible

    def _repondre(self, code, contenu, type_contenu):
        donnees = contenu.encode("utf-8")
        self.send_response(code)
        self.send_header("Content-Type", type_contenu)
        self.send_header("Content-Length", str(len(donnees)))
        self.send_header("Access-Control-Allow-Origin", "*")
        self.end_headers()
        self.wfile.write(donnees)

    def _json(self, code, objet):
        self._repondre(code, json.dumps(objet, ensure_ascii=False), "application/json; charset=utf-8")

    def _refuser(self, code, raison):
        print(f"[{datetime.now().strftime('%H:%M:%S')}] Mesure refusée ({code}) : {raison}")
        self._json(code, {"erreur": raison})

    def do_POST(self):
        if urlparse(self.path).path != "/api/v1/mesures":
            return self._json(404, {"erreur": "route inconnue, utilisez POST /api/v1/mesures"})
        if self.headers.get("Authorization", "") != f"Bearer {self.server.jeton}":
            return self._refuser(401, "jeton absent ou incorrect (JETON_CAPTEUR dans config.h)")
        try:
            longueur = int(self.headers.get("Content-Length", "0"))
        except ValueError:
            longueur = -1
        if not 0 < longueur <= 4096:
            return self._refuser(400, "corps vide ou trop long")
        try:
            donnees = json.loads(self.rfile.read(longueur).decode("utf-8"))
        except (UnicodeDecodeError, json.JSONDecodeError) as e:
            return self._refuser(400, f"JSON invalide ({e})")
        try:
            mesure = valider(donnees)
        except ValueError as e:
            return self._refuser(400, str(e))
        ligne = self.server.registre.enregistrer(mesure)
        if ligne is None:
            print(f"[{datetime.now().strftime('%H:%M:%S')}] {mesure['device_id']}  n°{mesure['seq']} "
                  "déjà reçue (doublon ignoré)")
            return self._json(200, {"statut": "doublon", "seq": mesure["seq"]})
        afficher(ligne)
        self._json(201, {"statut": "enregistree", "seq": mesure["seq"], "etat": ligne["etat"],
                         "compteur": int(ligne["compteur"]), "niveau": ligne["niveau"]})

    def do_GET(self):
        url = urlparse(self.path)
        if url.path == "/api/v1/mesures":
            try:
                n = max(1, min(500, int(parse_qs(url.query).get("n", ["20"])[0])))
            except ValueError:
                n = 20
            return self._json(200, [ligne_vers_json(r) for r in self.server.registre.dernieres(n)])
        if url.path in ("/", "/index.html"):
            return self._repondre(200, page_html(self.server.registre.dernieres(100)), "text/html; charset=utf-8")
        self._json(404, {"erreur": "page inconnue"})


def ip_locale():
    """Adresse IP du PC sur le réseau local (aucun paquet n'est envoyé)."""
    s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    try:
        s.connect(("10.255.255.255", 1))
        return s.getsockname()[0]
    except OSError:
        return "127.0.0.1"
    finally:
        s.close()


def lancer_serveur(port, jeton):
    try:
        serveur = ThreadingHTTPServer(("0.0.0.0", port), Gestionnaire)
    except OSError as e:
        print(f"Impossible d'ouvrir le port {port} ({e}). Un autre programme l'utilise ? Essayez --port 8081.")
        return 1
    serveur.registre = Registre(FICHIER_CSV)
    serveur.jeton = jeton
    adresse = f"http://{ip_locale()}:{port}/api/v1/mesures"
    print("Serveur de test prêt.")
    print(f"  Dans config.h  : #define SERVEUR_URL   \"{adresse}\"")
    print(f"                   #define JETON_CAPTEUR \"{jeton}\"")
    print(f"  Page web       : http://localhost:{port}/")
    print(f"  Fichier        : {FICHIER_CSV} ({len(serveur.registre.cles)} mesure(s) déjà enregistrée(s))")
    print("  Arrêt          : Ctrl+C")
    print("En attente des mesures...\n")
    try:
        serveur.serve_forever()
    except KeyboardInterrupt:
        print("\nServeur arrêté.")
    finally:
        serveur.server_close()
    return 0


# ---------- Simulation (réfrigérateur virtuel) ----------

def simuler(temperature, nombre, port, jeton):
    url = f"http://127.0.0.1:{port}/api/v1/mesures"
    ouvreur = request.build_opener(request.ProxyHandler({}))  # appel local : ignorer un éventuel proxy
    base = int(time.time() * 1000)  # numéros uniques d'un lancement à l'autre
    for i in range(nombre):
        corps = {"device_id": "LAB1-FRIGO-TEST-T1", "seq": base + i,
                 "ts": iso(datetime.now(timezone.utc)), "temperature_c": temperature,
                 "humidity_pct": 50.0, "fw": "simulation", "source": "simulee"}
        req = request.Request(url, data=json.dumps(corps).encode("utf-8"), method="POST",
                              headers={"Content-Type": "application/json", "Authorization": f"Bearer {jeton}"})
        try:
            with ouvreur.open(req, timeout=5) as r:
                rep = json.loads(r.read().decode("utf-8"))
            if rep.get("statut") == "doublon":
                print(f"Relevé simulé {i + 1}/{nombre} : déjà reçu (doublon)")
                continue
            texte = f"Relevé simulé {i + 1}/{nombre} : {temperature:.2f} °C, {rep.get('etat')}"
            if rep.get("compteur"):
                texte += f", compteur {rep['compteur']}, niveau {rep['niveau']}"
            print(texte)
        except error.HTTPError as e:
            print(f"Refusé par le serveur ({e.code}) : {e.read().decode('utf-8', 'replace')}")
            return 1
        except error.URLError:
            print("Serveur injoignable : lancez d'abord « python serveur_test.py » dans une autre fenêtre.")
            return 1
    return 0


def main():
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(errors="replace", line_buffering=True)
    parseur = argparse.ArgumentParser(description="Serveur de test des mesures du capteur.")
    parseur.add_argument("--port", type=int, default=PORT, help=f"port d'écoute (par défaut {PORT})")
    parseur.add_argument("--jeton", default=JETON, help="jeton attendu dans l'en-tête Authorization")
    sous = parseur.add_subparsers(dest="commande")
    sim = sous.add_parser("simuler", help="envoyer des relevés simulés au serveur déjà lancé")
    sim.add_argument("temperature", type=float, help="température simulée en °C, ex. 9.5")
    sim.add_argument("nombre", type=int, nargs="?", default=1, help="nombre de relevés (1 par défaut)")
    args = parseur.parse_args()
    if args.commande == "simuler":
        return simuler(args.temperature, max(1, args.nombre), args.port, args.jeton)
    return lancer_serveur(args.port, args.jeton)


if __name__ == "__main__":
    sys.exit(main())
