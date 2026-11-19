"""Réglages du serveur : variables d'environnement, ou fichier .env à la racine du serveur."""
from __future__ import annotations

import os
import secrets
from dataclasses import dataclass, replace
from pathlib import Path

RACINE = Path(__file__).resolve().parent.parent


def _charger_env(fichier: Path) -> None:
    """Lit un fichier .env (CLE=valeur par ligne). Les vraies variables d'environnement restent prioritaires."""
    if not fichier.exists():
        return
    try:
        contenu = fichier.read_text(encoding="utf-8-sig")
    except UnicodeDecodeError:  # fichier enregistré en « ANSI » par un ancien Bloc-notes
        contenu = fichier.read_text(encoding="cp1252", errors="replace")
    for ligne in contenu.splitlines():
        ligne = ligne.strip()
        if not ligne or ligne.startswith("#") or "=" not in ligne:
            continue
        cle, valeur = ligne.split("=", 1)
        valeur = valeur.strip()
        if len(valeur) >= 2 and valeur[0] == valeur[-1] and valeur[0] in "\"'":
            valeur = valeur[1:-1]
        os.environ.setdefault(cle.strip(), valeur)


def _oui(valeur: str) -> bool:
    return valeur.strip().lower() in ("1", "oui", "yes", "true", "vrai")


@dataclass(frozen=True)
class Reglages:
    dossier_donnees: Path
    base_de_donnees: str
    url_publique: str
    fuseau: str
    hote: str
    port: int
    ntfy_serveur: str
    ntfy_jeton: str
    ntfy_relais_ack: bool
    ntfy_sujet_ack: str
    telegram_jeton: str
    telegram_api: str
    callmebot_api: str
    callmebot_whatsapp: str
    appel_langue: str
    telegram_alertes_personnelles: bool
    smtp_hote: str
    smtp_port: int
    smtp_utilisateur: str
    smtp_mot_de_passe: str
    smtp_expediteur: str
    smtp_starttls: bool
    admin_email: str
    admin_mot_de_passe: str
    capteur_jeton_initial: str
    dossier_sauvegardes: Path
    sauvegardes_a_garder: int
    ping_supervision_url: str = ""
    taches_de_fond: bool = True

    def avec(self, **changements) -> "Reglages":
        return replace(self, **changements)


def charger_reglages(fichier_env: Path | None = None) -> Reglages:
    _charger_env(fichier_env or RACINE / ".env")
    env = os.environ.get
    dossier = Path(env("DOSSIER_DONNEES", str(RACINE / "donnees"))).resolve()
    port = int(env("PORT", "8080"))
    return Reglages(
        dossier_donnees=dossier,
        base_de_donnees=env("BASE_DE_DONNEES", f"sqlite:///{(dossier / 'monitoring.db').as_posix()}"),
        url_publique=env("URL_PUBLIQUE", f"http://localhost:{port}").rstrip("/"),
        fuseau=env("FUSEAU", "Africa/Casablanca"),
        hote=env("HOTE", "0.0.0.0"),
        port=port,
        ntfy_serveur=env("NTFY_SERVEUR", "https://ntfy.sh").rstrip("/"),
        ntfy_jeton=env("NTFY_JETON", ""),
        ntfy_relais_ack=_oui(env("NTFY_RELAIS_ACK", "oui")),
        ntfy_sujet_ack=env("NTFY_SUJET_ACK", "").strip(),
        telegram_jeton=env("TELEGRAM_JETON", ""),
        telegram_api=env("TELEGRAM_API", "https://api.telegram.org").rstrip("/"),
        callmebot_api=env("CALLMEBOT_API", "https://api.callmebot.com").rstrip("/"),
        # Numéro WhatsApp de CallMeBot pour l'activation (il change parfois : voir callmebot.com)
        callmebot_whatsapp=env("CALLMEBOT_WHATSAPP", "+34 621 062 163"),
        appel_langue=env("APPEL_LANGUE", "fr-FR-Standard-A"),
        # Par défaut, Telegram reçoit les informations et les messages, jamais les alarmes : elles sonnent sur ntfy.
        telegram_alertes_personnelles=_oui(env("TELEGRAM_ALERTES_PERSONNELLES", "non")),
        smtp_hote=env("SMTP_HOTE", ""),
        smtp_port=int(env("SMTP_PORT", "587")),
        smtp_utilisateur=env("SMTP_UTILISATEUR", ""),
        smtp_mot_de_passe=env("SMTP_MOT_DE_PASSE", ""),
        smtp_expediteur=env("SMTP_EXPEDITEUR", env("SMTP_UTILISATEUR", "")),
        smtp_starttls=_oui(env("SMTP_STARTTLS", "oui")),
        admin_email=env("ADMIN_EMAIL", "admin@labo.local").strip().lower(),
        admin_mot_de_passe=env("ADMIN_MOT_DE_PASSE", ""),
        capteur_jeton_initial=env("CAPTEUR_JETON_INITIAL", "jeton-test-frigo01"),
        dossier_sauvegardes=Path(env("DOSSIER_SAUVEGARDES", str(dossier / "sauvegardes"))).resolve(),
        sauvegardes_a_garder=int(env("SAUVEGARDES_A_GARDER", "30")),
        ping_supervision_url=env("PING_SUPERVISION_URL", "").strip(),
        taches_de_fond=_oui(env("TACHES_DE_FOND", "oui")),
    )


def sujet_ack_ntfy(dossier: Path) -> str:
    """Sujet ntfy où les boutons « J'ai vu » déposent leur ACK. Nom aléatoire, créé au premier démarrage."""
    dossier.mkdir(parents=True, exist_ok=True)
    fichier = dossier / "sujet_ack_ntfy.txt"
    if not fichier.exists():
        fichier.write_text("ack-" + secrets.token_urlsafe(18), encoding="ascii")
    return fichier.read_text(encoding="ascii").strip()


def cle_secrete(dossier: Path) -> bytes:
    """Clé qui signe les liens d'ACK. Créée au premier démarrage, gardée dans le dossier des données."""
    dossier.mkdir(parents=True, exist_ok=True)
    fichier = dossier / "cle_secrete.txt"
    if not fichier.exists():
        fichier.write_text(secrets.token_hex(32), encoding="ascii")
    return bytes.fromhex(fichier.read_text(encoding="ascii").strip())
