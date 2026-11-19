"""QR codes en SVG compact (encodeur QR de ReportLab, déjà installé) : abonner un téléphone à ntfy en un scan."""
from __future__ import annotations

from urllib.parse import quote, urlsplit

from reportlab.graphics.barcode import qrencoder


def lien_ntfy(serveur_ntfy: str, sujet: str, nom_affiche: str) -> str:
    """Lien ntfy://hôte/sujet que l'application ntfy (Android) ouvre directement sur ce sujet."""
    morceaux = urlsplit(serveur_ntfy)
    lien = f"ntfy://{morceaux.netloc}{morceaux.path.rstrip('/')}/{sujet}?display={quote(nom_affiche)}"
    return lien + ("&secure=false" if morceaux.scheme == "http" else "")


def qr_svg(texte: str, taille: int = 168) -> str:
    """Image SVG du QR code (une seule forme par ligne de modules, quelques Ko)."""
    qr = qrencoder.QRCode(None, qrencoder.QRErrorCorrectLevel.M)
    qr.addData(texte)
    qr.make()
    n = qr.getModuleCount()
    marge = 4  # zone blanche autour, nécessaire à la lecture
    traits = []
    for ligne in range(n):
        colonne = 0
        while colonne < n:
            if not qr.isDark(ligne, colonne):
                colonne += 1
                continue
            debut = colonne
            while colonne < n and qr.isDark(ligne, colonne):
                colonne += 1
            longueur = colonne - debut
            traits.append(f"M{debut + marge} {ligne + marge}h{longueur}v1h-{longueur}z")
    cote = n + 2 * marge
    return (f'<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 {cote} {cote}" width="{taille}" '
            f'height="{taille}" shape-rendering="crispEdges" role="img" aria-label="QR code">'
            f'<rect width="{cote}" height="{cote}" fill="#fff"/><path fill="#000" d="{"".join(traits)}"/></svg>')
