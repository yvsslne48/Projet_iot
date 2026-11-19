"""Rapport d'audit en PDF : synthèse, courbe, excursions, ACK, tickets, trous de données."""
from __future__ import annotations

import io
from datetime import datetime, timedelta

from reportlab.graphics.shapes import Drawing, Line, PolyLine, Rect, String
from reportlab.lib import colors
from reportlab.lib.enums import TA_LEFT
from reportlab.lib.pagesizes import A4
from reportlab.lib.styles import ParagraphStyle
from reportlab.lib.units import mm
from reportlab.pdfgen import canvas as canvas_pdf
from reportlab.platypus import KeepTogether, Paragraph, SimpleDocTemplate, Spacer, Table, TableStyle
from xml.sax.saxutils import escape

from sqlalchemy import select
from sqlalchemy.orm import Session

from . import parametres, statistiques
from .modeles import Refrigerateur, Ticket, Utilisateur
from .temps import duree_lisible, en_local, heure_locale, temperature_texte

ENCRE = colors.HexColor("#1d2330")
DOUX = colors.HexColor("#5c6475")
BORD = colors.HexColor("#d9dde5")
FOND = colors.HexColor("#f4f6f9")
VERT = colors.HexColor("#1b7f3b")
ROUGE = colors.HexColor("#c62828")
BLEU = colors.HexColor("#1f5fbf")
BANDE = colors.HexColor("#e3f2e7")

STYLE = ParagraphStyle("texte", fontName="Helvetica", fontSize=9, leading=12, textColor=ENCRE, alignment=TA_LEFT)
PETIT = ParagraphStyle("petit", parent=STYLE, fontSize=8, leading=10, textColor=DOUX)
TITRE = ParagraphStyle("titre", parent=STYLE, fontName="Helvetica-Bold", fontSize=17, leading=21)
SECTION = ParagraphStyle("section", parent=STYLE, fontName="Helvetica-Bold", fontSize=12, leading=16,
                         spaceBefore=10, spaceAfter=4)
CELLULE = ParagraphStyle("cellule", parent=STYLE, fontSize=8, leading=10)
CELLULE_G = ParagraphStyle("cellule_g", parent=CELLULE, fontName="Helvetica-Bold")
IMPACTS = {"a_evaluer": "à évaluer", "aucun": "aucun", "quarantaine": "quarantaine", "destruction": "destruction"}
STATUTS = {"ouvert": "ouvert", "acquitte": "acquitté", "en_traitement": "en traitement", "resolu": "résolu",
           "cloture": "clôturé"}


def pourcent(valeur: float | None) -> str:
    """33,3 % (virgule décimale, comme les températures)."""
    return "—" if valeur is None else f"{valeur:.1f} %".replace(".", ",")


def _p(texte, style=CELLULE) -> Paragraph:
    return Paragraph(escape(str(texte)) if texte not in (None, "") else "—", style)


class _CanevasNumerote(canvas_pdf.Canvas):
    """Ajoute « page x / y » et le pied de page une fois le nombre total de pages connu."""

    pied = ""

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self._pages = []

    def showPage(self):
        self._pages.append(dict(self.__dict__))
        self._startPage()

    def save(self):
        total = len(self._pages)
        for etat in self._pages:
            self.__dict__.update(etat)
            self.setFont("Helvetica", 7.5)
            self.setFillColor(DOUX)
            self.drawString(18 * mm, 10 * mm, self.pied)
            self.drawRightString(A4[0] - 18 * mm, 10 * mm, f"page {self._pageNumber} / {total}")
            super().showPage()
        super().save()


def _courbe(mesures, frigo: Refrigerateur, debut: datetime, fin: datetime, fuseau: str, intervalle: timedelta,
            largeur: float, hauteur: float = 62 * mm) -> Drawing:
    d = Drawing(largeur, hauteur)
    gauche, bas, droite, haut = 30, 22, largeur - 6, hauteur - 8
    temps = [m.temperature_c for m in mesures]
    t_bas = min([frigo.t_min - 2] + temps) - 0.5
    t_haut = max([frigo.t_max + 2] + temps) + 0.5
    duree = (fin - debut).total_seconds() or 1

    def x(ts: datetime) -> float:
        return gauche + (droite - gauche) * (ts - debut).total_seconds() / duree

    def y(t: float) -> float:
        return bas + (haut - bas) * (t - t_bas) / (t_haut - t_bas)

    d.add(Rect(gauche, y(frigo.t_min), droite - gauche, y(frigo.t_max) - y(frigo.t_min), fillColor=BANDE,
               strokeColor=None))
    pas = 1 if t_haut - t_bas <= 12 else (2 if t_haut - t_bas <= 24 else 5)
    graduation = int(t_bas) + (1 if t_bas > int(t_bas) else 0)
    while graduation <= t_haut:
        if graduation % pas == 0:
            d.add(Line(gauche, y(graduation), droite, y(graduation), strokeColor=BORD, strokeWidth=0.4))
            d.add(String(gauche - 4, y(graduation) - 2.5, f"{graduation}", fontName="Helvetica", fontSize=6.5,
                         fillColor=DOUX, textAnchor="end"))
        graduation += 1
    for limite in (frigo.t_min, frigo.t_max):
        d.add(Line(gauche, y(limite), droite, y(limite), strokeColor=VERT, strokeWidth=0.8, strokeDashArray=[3, 2]))
    d.add(String(gauche - 4, haut + 1, "°C", fontName="Helvetica", fontSize=6.5, fillColor=DOUX, textAnchor="end"))
    for i in range(5):
        repere = debut + (fin - debut) * i / 4
        d.add(String(x(repere), 8, heure_locale(repere, fuseau, "%d/%m %H:%M"), fontName="Helvetica", fontSize=6.5,
                     fillColor=DOUX, textAnchor="start" if i == 0 else ("end" if i == 4 else "middle")))
    d.add(Line(gauche, bas, droite, bas, strokeColor=DOUX, strokeWidth=0.6))

    points = [(m.ts_mesure, m.temperature_c) for m in mesures]
    if len(points) > 2400:  # réduction min/max par tranche : garde les pics visibles
        tranches: dict[int, list] = {}
        for ts, t in points:
            tranches.setdefault(int((ts - debut).total_seconds() / duree * 1200), []).append((ts, t))
        points = []
        for groupe in tranches.values():
            mini, maxi = min(groupe, key=lambda p: p[1]), max(groupe, key=lambda p: p[1])
            points += sorted({mini, maxi})
    def tracer(segment: list[float]) -> None:
        if len(segment) >= 4:
            d.add(PolyLine(segment, strokeColor=BLEU, strokeWidth=0.9))
        elif len(segment) == 2:  # un point isolé entre deux trous
            d.add(Rect(segment[0] - 1, segment[1] - 1, 2, 2, fillColor=BLEU, strokeColor=None))

    segment: list[float] = []
    precedent = None
    for ts, t in points:
        if precedent is not None and ts - precedent > 2 * intervalle:
            tracer(segment)
            segment = []
        segment += [x(ts), y(t)]
        precedent = ts
    tracer(segment)
    for ts, t in points:
        if t < frigo.t_min or t > frigo.t_max:
            d.add(Rect(x(ts) - 1.2, y(t) - 1.2, 2.4, 2.4, fillColor=ROUGE, strokeColor=None))
    return d


def _tableau(entetes: list[str], lignes: list[list], largeurs: list[float]) -> Table:
    donnees = [[_p(e, CELLULE_G) for e in entetes]] + [[c if isinstance(c, Paragraph) else _p(c) for c in ligne]
                                                         for ligne in lignes]
    table = Table(donnees, colWidths=largeurs, repeatRows=1)
    table.setStyle(TableStyle([
        ("BACKGROUND", (0, 0), (-1, 0), FOND), ("LINEBELOW", (0, 0), (-1, 0), 0.6, DOUX),
        ("LINEBELOW", (0, 1), (-1, -1), 0.3, BORD), ("VALIGN", (0, 0), (-1, -1), "TOP"),
        ("TOPPADDING", (0, 0), (-1, -1), 3), ("BOTTOMPADDING", (0, 0), (-1, -1), 3),
        ("LEFTPADDING", (0, 0), (-1, -1), 3), ("RIGHTPADDING", (0, 0), (-1, -1), 3),
    ]))
    return table


def generer(*, frigo: Refrigerateur, stats: dict, tickets: dict[int, Ticket], noms: dict[int, str],
            debut: datetime, fin: datetime, fuseau: str, intervalle: timedelta, genere_par: str,
            genere_le: datetime, reference: str) -> bytes:
    tampon = io.BytesIO()
    marge = 18 * mm
    doc = SimpleDocTemplate(tampon, pagesize=A4, leftMargin=marge, rightMargin=marge, topMargin=16 * mm,
                            bottomMargin=18 * mm, title=f"Rapport de température {frigo.nom}",
                            author="Monitoring des réfrigérateurs", subject=reference)
    largeur = A4[0] - 2 * marge
    histoire = []

    zone = en_local(debut, fuseau).tzname()
    histoire.append(Paragraph(f"Rapport de température — {escape(frigo.nom)}", TITRE))
    histoire.append(Paragraph(
        f"{escape(frigo.site.nom if frigo.site else '')} · {escape(frigo.emplacement or 'emplacement non renseigné')} · "
        f"du {heure_locale(debut, fuseau)} au {heure_locale(fin, fuseau)} ({fuseau}, {zone}) · référence {reference}",
        PETIT))
    histoire.append(Spacer(1, 6))

    problemes = []
    if stats["nb_hors_plage"]:
        problemes.append(f"{stats['nb_hors_plage']} relevé(s) hors de la plage "
                         f"{temperature_texte(frigo.t_min)} à {temperature_texte(frigo.t_max)}")
    if stats["nb_excursions"]:
        problemes.append(f"{stats['nb_excursions']} excursion(s), dont {stats['nb_critiques']} critique(s)")
    if stats["completude_pct"] < 95:
        problemes.append(f"données incomplètes : {pourcent(stats['completude_pct'])} des relevés attendus")
    conforme = not problemes
    verdict = Table([[Paragraph(f"<font color='{'#1b7f3b' if conforme else '#c62828'}'><b>"
                                f"{'CONFORME' if conforme else 'NON CONFORME'}</b></font>", TITRE),
                      Paragraph("Aucun relevé hors plage et au moins 95 % des relevés attendus reçus." if conforme
                                else escape(" · ".join(problemes)) + ". Détail et décisions ci-dessous.", STYLE)]],
                    colWidths=[48 * mm, largeur - 48 * mm])
    verdict.setStyle(TableStyle([("BOX", (0, 0), (-1, -1), 1, VERT if conforme else ROUGE),
                                 ("VALIGN", (0, 0), (-1, -1), "MIDDLE"), ("LEFTPADDING", (0, 0), (-1, -1), 8),
                                 ("TOPPADDING", (0, 0), (-1, -1), 6), ("BOTTOMPADDING", (0, 0), (-1, -1), 6)]))
    histoire += [verdict, Spacer(1, 8)]

    def chiffre(libelle, valeur):
        return [_p(libelle, CELLULE), _p(valeur, CELLULE_G)]

    sonde = frigo.sondes[0] if frigo.sondes else None
    echeance = sonde.echeance_etalonnage if sonde else None
    etalonnage = "non renseigné"
    if sonde and sonde.certificat:
        etalonnage = f"certificat {sonde.certificat}"
    if echeance:
        etalonnage += f", échéance {heure_locale(echeance, fuseau, '%d/%m/%Y')}"
        if echeance < genere_le:
            etalonnage += " (DÉPASSÉE)"
    chiffres = [
        chiffre("Relevés reçus / attendus", f"{stats['nb_mesures']} / {stats['attendues']} "
                                           f"({pourcent(stats['completude_pct'])})"),
        chiffre("Relevés dans la plage", pourcent(stats["pct_dans_plage"])),
        chiffre("Température min / max", f"{temperature_texte(stats['t_min'])} / {temperature_texte(stats['t_max'])}"
                if stats["t_min"] is not None else "—"),
        chiffre("Température moyenne", temperature_texte(stats["t_moyenne"]) if stats["t_moyenne"] is not None else "—"),
        chiffre("Excursions (dont critiques)", f"{stats['nb_excursions']} ({stats['nb_critiques']})"),
        chiffre("Trous de données", f"{len(stats['trous'])}"),
        chiffre("Saisies manuelles / reçues en différé", f"{stats['nb_manuelles']} / {stats['nb_differees']}"),
        chiffre("Sonde", f"{sonde.device_id} {('(' + sonde.modele + ')') if sonde.modele else ''}" if sonde else "—"),
        chiffre("Étalonnage", etalonnage),
    ]
    moitie = (len(chiffres) + 1) // 2
    grille = [chiffres[i] + (chiffres[i + moitie] if i + moitie < len(chiffres) else [_p(""), _p("")])
              for i in range(moitie)]
    t = Table(grille, colWidths=[largeur * 0.27, largeur * 0.23, largeur * 0.27, largeur * 0.23])
    t.setStyle(TableStyle([("LINEBELOW", (0, 0), (-1, -1), 0.3, BORD), ("VALIGN", (0, 0), (-1, -1), "TOP"),
                           ("TOPPADDING", (0, 0), (-1, -1), 3), ("BOTTOMPADDING", (0, 0), (-1, -1), 3)]))
    histoire += [t, Spacer(1, 8)]

    histoire.append(Paragraph("Courbe de température", SECTION))
    if stats["mesures"]:
        histoire.append(_courbe(stats["mesures"], frigo, debut, fin, fuseau, intervalle, largeur))
        histoire.append(Paragraph(f"Bande verte : plage autorisée ({temperature_texte(frigo.t_min)} à "
                                  f"{temperature_texte(frigo.t_max)}). Points rouges : relevés hors plage. "
                                  "Une coupure de la courbe signale un trou de données.", PETIT))
    else:
        histoire.append(Paragraph("Aucune mesure sur la période.", STYLE))

    histoire.append(Paragraph("Excursions de température", SECTION))
    if stats["excursions"]:
        lignes = []
        for e in stats["excursions"]:
            extreme = e.extreme()
            fin_e = e.fin or genere_le
            premier = (f"{noms.get(e.premier_ack_par, '?')}, {heure_locale(e.premier_ack_le, fuseau, '%d/%m %H:%M')}"
                       if e.premier_ack_le else "aucun ACK")
            messages = "; ".join(f"{noms.get(a.utilisateur_id, '?')} : {a.message}" for a in e.acquittements if a.message)
            ticket = tickets.get(e.id)
            lignes.append([heure_locale(e.debut, fuseau, "%d/%m %H:%M"),
                           heure_locale(e.fin, fuseau, "%d/%m %H:%M") if e.fin else "en cours",
                           duree_lisible(fin_e - e.debut) + (" CRITIQUE" if e.critique_le else ""),
                           temperature_texte(extreme), ("N1" if e.niveau_max == 1 else f"N1 à N{e.niveau_max}") if e.niveau_max else "—",
                           premier, messages or "—", ticket.numero if ticket else "—"])
        histoire.append(_tableau(["Début", "Fin", "Durée", "Extrême", "Prévenus", "Premier ACK", "Messages", "Ticket"],
                                 lignes, [x * largeur for x in (0.1, 0.1, 0.11, 0.08, 0.09, 0.15, 0.27, 0.1)]))
    else:
        histoire.append(Paragraph("Aucune excursion sur la période.", STYLE))

    histoire.append(Paragraph("Tickets et décisions sur les réactifs", SECTION))
    tickets_liste = [tickets[e.id] for e in stats["excursions"] if e.id in tickets]
    if tickets_liste:
        histoire.append(_tableau(
            ["Ticket", "Statut", "Cause", "Impact sur les réactifs", "Action corrective"],
            [[tk.numero, STATUTS.get(tk.statut, tk.statut), tk.cause,
              IMPACTS.get(tk.impact_reactifs, tk.impact_reactifs) + (f" ({tk.lots})" if tk.lots else ""),
              tk.action_corrective] for tk in tickets_liste],
            [x * largeur for x in (0.11, 0.11, 0.28, 0.2, 0.3)]))
    else:
        histoire.append(Paragraph("Aucun ticket lié à une excursion sur la période.", STYLE))

    histoire.append(Paragraph("Trous de données", SECTION))
    if stats["trous"]:
        histoire.append(_tableau(["Début", "Fin", "Durée"],
                                 [[heure_locale(tr["debut"], fuseau), heure_locale(tr["fin"], fuseau),
                                   duree_lisible(timedelta(minutes=tr["duree_min"]))] for tr in stats["trous"][:200]],
                                 [largeur * 0.3, largeur * 0.3, largeur * 0.2]))
        if len(stats["trous"]) > 200:
            histoire.append(Paragraph(f"... et {len(stats['trous']) - 200} autres (voir l'export CSV).", PETIT))
    else:
        histoire.append(Paragraph(f"Aucun intervalle de plus de {duree_lisible(2 * intervalle)} sans mesure.", STYLE))

    histoire.append(Spacer(1, 10))
    histoire.append(KeepTogether([Paragraph(
        "Les mesures et le journal d'audit sont en ajout seul. L'empreinte SHA-256 de ce fichier est enregistrée "
        f"dans le journal d'audit (action « rapport_genere », référence {reference}) : un fichier modifié n'aura "
        "plus la même empreinte. Les mesures simulées sont exclues de ce rapport.", PETIT)]))

    _CanevasNumerote.pied = (f"Généré le {heure_locale(genere_le, fuseau)} par {genere_par} · référence {reference}")
    doc.build(histoire, canvasmaker=_CanevasNumerote)
    return tampon.getvalue()


def construire_pdf(db: Session, reglages, frigo: Refrigerateur, debut: datetime, fin: datetime, auteur: str,
                   quand: datetime, reference: str) -> bytes:
    """Rapport d'audit PDF (sans l'inscrire au journal : c'est à l'appelant de le faire)."""
    stats = statistiques.calculer(db, frigo, debut, fin)
    ids = [e.id for e in stats["excursions"]]
    tickets = {t.excursion_id: t for t in db.scalars(select(Ticket).where(Ticket.excursion_id.in_(ids)))} if ids else {}
    noms = {x.id: x.nom for x in db.scalars(select(Utilisateur))}
    return generer(frigo=frigo, stats=stats, tickets=tickets, noms=noms, debut=debut, fin=fin, fuseau=reglages.fuseau,
                   intervalle=timedelta(minutes=parametres.lire(db, "intervalle_releve_min")), genere_par=auteur,
                   genere_le=quand, reference=reference)
