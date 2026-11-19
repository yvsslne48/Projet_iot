"""Génère les 4 sons d'alarme (un par niveau) dans monitoring/statique/sons/.

Usage :  python outils/generer_sons.py        (demande numpy et ffmpeg ; inutile en exploitation, les fichiers sont livrés)

Deux versions de chaque son : longue (10 à 20 s, tableau de bord) et courte dans telegram/ (moins de 5 s et
300 Ko, la limite des sons de notification personnalisés de Telegram). Pour utiliser vos propres sons, déposez
n1.mp3... dans « donnees/sons » (tableau de bord) et « donnees/sons/telegram » (Telegram).
"""
import subprocess
import sys
import tempfile
import wave
from pathlib import Path

import numpy as np

TAUX = 44100
SORTIE = Path(__file__).resolve().parent.parent / "monitoring" / "statique" / "sons"


def tonalite(freq, duree, volume=0.6):
    t = np.arange(int(TAUX * duree)) / TAUX
    onde = np.sign(np.sin(2 * np.pi * freq * t)) * 0.5 + np.sin(2 * np.pi * freq * t) * 0.5  # carré adouci
    attaque = np.minimum(1, t / 0.01) * np.minimum(1, (duree - t) / 0.03)
    return onde * attaque * volume


def silence(duree):
    return np.zeros(int(TAUX * duree))


def balayage(f0, f1, duree, volume=0.7):
    t = np.arange(int(TAUX * duree)) / TAUX
    freq = f0 + (f1 - f0) * (t / duree)
    phase = 2 * np.pi * np.cumsum(freq) / TAUX
    onde = np.sign(np.sin(phase)) * 0.4 + np.sin(phase) * 0.6
    return onde * np.minimum(1, t / 0.02) * np.minimum(1, (duree - t) / 0.05) * volume


# Un « motif » par niveau, répété pour remplir la durée voulue (motifs entiers : pas de coupure en plein bip).
MOTIFS = {
    # N1 : trois bips posés (technicien)
    "n1": np.concatenate([tonalite(880, .30), silence(.25), tonalite(880, .30), silence(.25), tonalite(1175, .45), silence(.6)]),
    # N2 : deux tons alternés rapides (superviseur)
    "n2": np.concatenate([np.concatenate([tonalite(988, .18), tonalite(1319, .18)]) for _ in range(4)] + [silence(.4)]),
    # N3 : sirène montante-descendante (directeur)
    "n3": np.concatenate([balayage(600, 1400, .8), balayage(1400, 600, .8)]),
    # Critique (10 h) : sirène aiguë très rapide
    "critique": np.concatenate([balayage(900, 1800, .25), balayage(1800, 900, .25)] * 2),
}
# Durées visées en secondes : tableau de bord (long, pour attirer l'attention) et Telegram (limite : 5 s).
DUREES_LONGUES = {"n1": 10, "n2": 12, "n3": 15, "critique": 20}
DUREE_TELEGRAM = 4.9


def repeter(motif, duree_max):
    """Répète le motif autant de fois qu'il tient entièrement dans duree_max secondes."""
    return np.tile(motif, max(1, int(duree_max * TAUX // len(motif))))


def ecrire_mp3(donnees, cible: Path, limite_s: float, limite_octets: int) -> None:
    pcm = (np.clip(donnees, -1, 1) * 32767).astype("<i2")
    with tempfile.TemporaryDirectory() as tmp:
        wav = Path(tmp) / "son.wav"
        with wave.open(str(wav), "wb") as f:
            f.setnchannels(1), f.setsampwidth(2), f.setframerate(TAUX)
            f.writeframes(pcm.tobytes())
        cible.parent.mkdir(parents=True, exist_ok=True)
        subprocess.run(["ffmpeg", "-y", "-loglevel", "error", "-i", str(wav), "-codec:a", "libmp3lame",
                        "-b:a", "96k", str(cible)], check=True)
    duree, taille = len(donnees) / TAUX, cible.stat().st_size
    assert duree <= limite_s and taille < limite_octets, f"{cible.name} dépasse les limites"
    print(f"{cible.relative_to(SORTIE)}: {duree:.1f} s, {taille / 1000:.0f} Ko")


def main() -> None:
    for nom, motif in MOTIFS.items():
        ecrire_mp3(repeter(motif, DUREES_LONGUES[nom]), SORTIE / f"{nom}.mp3", 25, 1_000_000)
        ecrire_mp3(repeter(motif, DUREE_TELEGRAM), SORTIE / "telegram" / f"{nom}.mp3", 5, 300_000)


if __name__ == "__main__":
    sys.exit(main())
