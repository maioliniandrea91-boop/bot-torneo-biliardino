"""
Foglio grafico A4 della lista squadre (stesso stile della locandina), pubblicato
nel gruppo con la lista testuale in didascalia. Solo Pillow, niente Telegram.

    from foglio_squadre import genera_foglio
    jpg = genera_foglio("16/10 Rollerball", ["Antonio-Eva", ...], massimo=16, confermato=True)
"""
import io
import re
from datetime import date

from PIL import Image, ImageDraw

from locandina import (BIANCO, BORDO_A, BORDO_B, BORDO_C, FONT_CORSIVO, FONT_TITOLI, GIORNI, IMG_BILIARDINO,
                       IMG_MASCOTTE, LIME, MAGENTA, MESI, NERO, ROSA_NEON, ROSA_SCURO, SFONDO, _baseline, _font,
                       _larghezza, _poligono, _scrivi, _testo_neon)

W, H = 1240, 1754          # A4 a 150 dpi
MARGINE = 60
LIBERO = (74, 205, 170)    # posto ancora libero: verde spento, si accende con la coppia
UNA_COLONNA_FINO_A = 6    # oltre, due colonne: righe sempre leggibili dal telefono
ALONI = [(4, ROSA_SCURO), (16, ROSA_NEON), (32, ROSA_NEON)]


def _corpo(testo: str, massimo: int, larghezza: float, minimo: int = 24):
    """Font dei titoli più grande possibile che sta in `larghezza`."""
    f = _font(FONT_TITOLI, massimo)
    while _larghezza(testo, f) > larghezza and f.size > minimo:
        f = _font(FONT_TITOLI, f.size - 2)
    return f


def _accorcia(testo: str, f, larghezza: float) -> str:
    if _larghezza(testo, f) <= larghezza:
        return testo
    while testo and _larghezza(testo + "...", f) > larghezza:
        testo = testo[:-1]
    return testo.rstrip() + "..."


def _titolo_torneo(nome: str, data_torneo: date | None) -> tuple[str, str]:
    """('ROLLERBALL', 'VENERDÌ 16 OTTOBRE'): la data in testa al nome va nella sua riga."""
    if data_torneo is None:
        return nome.upper(), ""
    resto = re.sub(r"^\d{1,2}/\d{1,2}(/\d{2,4})?\s*", "", nome).strip() or nome
    return resto.upper(), f"{GIORNI[data_torneo.weekday()]} {data_torneo.day} {MESI[data_torneo.month - 1]}"


def _riga(img, rect, bordo, numero: int, nome: str | None):
    """Riga di una coppia; nome None = posto libero (solo il numero)."""
    x0, y0, x1, y1 = rect
    d = ImageDraw.Draw(img)
    d.polygon(_poligono(*rect, bordo), fill=LIME if nome else LIBERO)
    h = y1 - y0
    f_num = _font(FONT_TITOLI, int(h * 0.74))
    col_num = h * 1.05
    y = y0 + h / 2 + f_num.getbbox("H", anchor="ls")[1] / -2     # maiuscole centrate nella riga
    d.text((x0 + h * 0.2 + col_num / 2, y), str(numero), font=f_num, fill=ROSA_SCURO if nome else BIANCO, anchor="ms")
    if not nome:
        return
    spazio = x1 - x0 - h * 0.2 - col_num - h * 0.45
    testo = " - ".join(p.strip() for p in nome.split("-")).upper()
    f = _corpo(testo, int(h * 0.74), spazio)
    y = y0 + h / 2 + f.getbbox("H", anchor="ls")[1] / -2
    d.text((x0 + h * 0.3 + col_num, y), _accorcia(testo, f, spazio), font=f, fill=NERO, anchor="ls")


def genera_foglio(nome_torneo: str, coppie: list[str], massimo: int, confermato: bool,
                  data_torneo: date | None = None) -> bytes:
    img = Image.new("RGBA", (W, H), SFONDO + (255,))
    draw = ImageDraw.Draw(img)

    # Testata: SQUADRE + «iscritte» in corsivo neon + mascotte, come la locandina
    f_tit = _font(FONT_TITOLI, 290)
    _scrivi(draw, (MARGINE, _baseline(f_tit, 20, 0.9)), "SQUADRE", f_tit, MAGENTA, spaziatura=3)
    f_cor = _font(FONT_CORSIVO, 170)
    m = 80
    lw = int(_larghezza("iscritte", f_cor)) + 2 * m
    strato = Image.new("RGBA", (lw, 170 + 2 * m), (0, 0, 0, 0))
    rosa = (255, 58, 216)
    _testo_neon(strato, [(m, _baseline(f_cor, m, 1.0), "iscritte", f_cor, 0)],
                [(5, BIANCO), (16, rosa), (36, rosa), (60, rosa)])
    strato = strato.rotate(7, resample=Image.BICUBIC, expand=True)
    img.alpha_composite(strato, (int(500 - strato.width / 2), int(222 - strato.height / 2)))
    masc = Image.open(IMG_MASCOTTE).convert("RGBA")
    masc.thumbnail((250, 330), Image.LANCZOS)
    img.alpha_composite(masc, (W - MARGINE - masc.width, 20))

    # Torneo e data
    titolo, riga_data = _titolo_torneo(nome_torneo, data_torneo)
    testi, y = [], 345
    for testo, corpo in ((titolo, 92), (riga_data, 74)):
        if testo:
            f = _corpo(testo, corpo, W - 2 * MARGINE)
            testo = _accorcia(testo, f, W - 2 * MARGINE)
            testi.append(((W - _larghezza(testo, f)) / 2, _baseline(f, y, 1.0), testo, f, 0))
            y += f.size + 8
    _testo_neon(img, testi, ALONI)
    alto = y + 22

    # Biliardino in fondo e, sopra, conteggio (e conferma solo a soglia raggiunta)
    b = Image.open(IMG_BILIARDINO).convert("RGBA")
    b = b.resize((W, round(b.height * W / b.width)), Image.LANCZOS).crop((0, 0, W, 230))
    img.alpha_composite(b, (0, H - 230))
    conto = f"{len(coppie)}/{massimo} COPPIE"
    righe = [(conto, 104)]
    if confermato:
        restano = massimo - len(coppie)
        liberi = ("AL COMPLETO" if restano <= 0 else
                 "ANCORA 1 POSTO" if restano == 1 else f"ANCORA {restano} POSTI")
        righe = [(f"{conto} - {liberi}", 80), ("TORNEO CONFERMATO!", 104)]
    basso = H - 230 - sum(c for _, c in righe) - 24
    testi, y = [], basso + 8
    for testo, corpo in righe:
        f = _corpo(testo, corpo, W - 2 * MARGINE)
        testi.append(((W - _larghezza(testo, f)) / 2, _baseline(f, y, 1.0), testo, f, 0))
        y += corpo
    _testo_neon(img, testi, ALONI)

    # Un posto per ogni coppia prevista: pieni in ordine di iscrizione, poi quelli liberi.
    # La griglia dipende dal massimo, quindi le coppie non si spostano man mano.
    posti = list(coppie) + [None] * (massimo - len(coppie))
    colonne = 1 if len(posti) <= UNA_COLONNA_FINO_A else 2
    per_col = max(1, -(-len(posti) // colonne))
    passo = min(132 if colonne == 1 else 112, (basso - 16 - alto) / per_col)
    gap = passo * 0.12
    largo = (W - 2 * MARGINE - 28 * (colonne - 1)) / colonne
    alto += max(0, (basso - 16 - alto - passo * per_col) / 2)     # pochi posti: blocco centrato
    bordi = (BORDO_A, BORDO_B, BORDO_C)
    for i, nome in enumerate(posti):
        col, r = divmod(i, per_col)
        x0, y0 = MARGINE + col * (largo + 28), alto + r * passo
        _riga(img, (x0, y0, x0 + largo, y0 + passo - gap), bordi[(r + col) % 3], i + 1, nome)

    out = io.BytesIO()
    img.convert("RGB").save(out, format="JPEG", quality=92)
    return out.getvalue()
