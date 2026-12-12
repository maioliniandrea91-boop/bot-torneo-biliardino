"""Anagrafica giocatori: rinomina, unisci, soprannomi, elimina, possibili doppioni.

Logica senza Telegram, usata dalla sotto-scheda «Giocatori» del pannello Tornei
(anagrafica_app.py) e dai comandi /rinominagiocatore e /unisci.

Le sfide sono legate all'id del giocatore; tornei e podi invece salvano il testo
«Nome1-Nome2». Rinomina e unione riscrivono anche quei testi (coppie di tutti i
tornei, podi, stato dell'app tornei), così storico, lista e medagliere mostrano
il nome giusto. Il vecchio nome resta comunque come soprannome.
"""
from __future__ import annotations

import difflib
import json
import unicodedata
from datetime import datetime

import statistiche as S
from database import get_torneo_attivo
from logica_tornei import Esito, _errore, _fase_app


def crea_tabelle(conn) -> None:
    S.crea_tabelle(conn)
    # coppie segnate «non sono la stessa persona»: non vengono più proposte come doppioni
    conn.execute("""
        CREATE TABLE IF NOT EXISTS giocatori_non_doppioni (
            a INTEGER NOT NULL, b INTEGER NOT NULL, PRIMARY KEY (a, b)
        )
    """)
    conn.commit()


def _giocatore(conn, gid):
    return conn.execute("SELECT id, nome FROM giocatori WHERE id = ?", (gid,)).fetchone()


def _alias(conn, gid) -> list[str]:
    return [r[0] for r in conn.execute(
        "SELECT alias FROM giocatori_alias WHERE giocatore_id = ? ORDER BY alias", (gid,))]


# ======================= TESTI DI TORNEI E PODI =======================

def _risolutore(conn):
    cache = {}

    def gid_di(nome: str):
        k = (nome or "").strip().lower()
        if k not in cache:
            row = S.cerca_giocatore(conn, k)
            cache[k] = row[0] if row else None
        return cache[k]
    return gid_di


def _nuova_coppia(testo: str, mappa: dict, gid_di) -> str | None:
    """'Marchino-Luca' con mappa {id Marchino: 'Marco'} -> 'Marco-Luca'. None se non cambia."""
    coppia = S.dividi_coppia(testo or "")
    if not coppia:
        return None
    nuovi = [mappa.get(gid_di(n), n.strip()) for n in coppia]
    if [n.strip() for n in coppia] == nuovi:
        return None
    return f"{nuovi[0]}-{nuovi[1]}"


def _sostituisci_json(obj, vecchi: dict):
    """Sostituisce chiavi e valori stringa uguali a un nome di coppia vecchio."""
    if isinstance(obj, dict):
        return {vecchi.get(k, k) if isinstance(k, str) else k: _sostituisci_json(v, vecchi) for k, v in obj.items()}
    if isinstance(obj, list):
        return [_sostituisci_json(v, vecchi) for v in obj]
    if isinstance(obj, str):
        return vecchi.get(obj, obj)
    return obj


def _tabella_esiste(conn, nome: str) -> bool:
    return conn.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name=?", (nome,)).fetchone() is not None


def testi_da_riscrivere(conn, mappa: dict) -> dict:
    """Cosa cambierebbe: {'squadre': [(id, torneo_id, vecchio, nuovo)], 'podi': [(torneo_id, col, vecchio, nuovo)]}."""
    gid_di = _risolutore(conn)
    squadre, podi = [], []
    for sid, tid, nome in conn.execute("SELECT id, torneo_id, nome_squadra FROM squadre"):
        nuovo = _nuova_coppia(nome, mappa, gid_di)
        if nuovo:
            squadre.append((sid, tid, nome, nuovo))
    for row in conn.execute("SELECT id, podio_primo, podio_secondo, podio_terzo FROM tornei"):
        for col, testo in zip(("podio_primo", "podio_secondo", "podio_terzo"), row[1:]):
            nuovo = _nuova_coppia(testo, mappa, gid_di)
            if nuovo:
                podi.append((row[0], col, testo, nuovo))
    return {"squadre": squadre, "podi": podi}


def _blocco_app_attiva(conn, cambi: dict) -> str | None:
    """Con l'app tornei in gironi/KO i nomi delle coppie del torneo attivo non si toccano."""
    tid, _ = get_torneo_attivo(conn)
    if _fase_app(conn, tid) in ("gironi", "ko") and any(t == tid for _, t, _, _ in cambi["squadre"]):
        return ("Il torneo attivo è in corso nell'app (gironi/fase finale) e contiene questo giocatore: "
                "riprova a torneo finito o chiuso.")
    return None


def _applica_testi(conn, cambi: dict) -> bool:
    """Scrive i testi nuovi (senza commit). Ritorna True se è cambiata la lista del torneo attivo."""
    tid_attivo, _ = get_torneo_attivo(conn)
    vecchi_per_torneo = {}
    for sid, tid, vecchio, nuovo in cambi["squadre"]:
        conn.execute("UPDATE squadre SET nome_squadra = ? WHERE id = ?", (nuovo, sid))
        vecchi_per_torneo.setdefault(tid, {})[vecchio] = nuovo
    for tid, col, vecchio, nuovo in cambi["podi"]:
        conn.execute(f"UPDATE tornei SET {col} = ? WHERE id = ?", (nuovo, tid))
        vecchi_per_torneo.setdefault(tid, {})[vecchio] = nuovo
    if _tabella_esiste(conn, "app_tornei"):   # stato dell'app tornei: le coppie sono chiavi e valori
        for tid, vecchi in vecchi_per_torneo.items():
            for tab, cols in (("app_tornei", ("stato", "proposte", "utenti")),
                              ("app_storia", ("stato", "proposte", "utenti"))):
                if not _tabella_esiste(conn, tab):
                    continue
                for row in conn.execute(f"SELECT rowid, {', '.join(cols)} FROM {tab} WHERE torneo_id = ?",
                                        (tid,)).fetchall():
                    nuovi = []
                    for v in row[1:]:
                        try:
                            nuovi.append(json.dumps(_sostituisci_json(json.loads(v), vecchi)) if v else v)
                        except ValueError:
                            nuovi.append(v)
                    conn.execute(f"UPDATE {tab} SET {', '.join(c + ' = ?' for c in cols)} WHERE rowid = ?",
                                 (*nuovi, row[0]))
    return any(t == tid_attivo for _, t, _, _ in cambi["squadre"])


# ======================= LETTURA =======================

def _conteggi(conn) -> tuple[dict, dict]:
    """(sfide per giocatore, tornei per giocatore) — tornei = coppie iscritte + podi senza iscritte."""
    sfide = {}
    for row in conn.execute("SELECT a1, a2, b1, b2 FROM sfide WHERE annullata = 0"):
        for p in set(row):
            sfide[p] = sfide.get(p, 0) + 1
    gid_di = _risolutore(conn)
    presenze = {}
    for tid, nome in conn.execute("SELECT torneo_id, nome_squadra FROM squadre"):
        for n in S.dividi_coppia(nome or "") or []:
            g = gid_di(n)
            if g:
                presenze.setdefault(g, set()).add(tid)
    for row in conn.execute("SELECT id, podio_primo, podio_secondo, podio_terzo FROM tornei"):
        for testo in row[1:]:
            for n in S.dividi_coppia(testo or "") or []:
                g = gid_di(n)
                if g:
                    presenze.setdefault(g, set()).add(row[0])
    return sfide, {g: len(t) for g, t in presenze.items()}


def elenco(conn, cerca: str = "") -> list[dict]:
    sfide, tornei = _conteggi(conn)
    collegati = {r[0] for r in conn.execute("SELECT giocatore_id FROM giocatori_telegram")}
    alias = {}
    for a, gid in conn.execute("SELECT alias, giocatore_id FROM giocatori_alias"):
        alias.setdefault(gid, []).append(a)
    cerca = " ".join((cerca or "").lower().split())
    out = []
    for gid, nome in conn.execute("SELECT id, nome FROM giocatori ORDER BY nome COLLATE NOCASE"):
        sopr = sorted(a for a in alias.get(gid, []) if a != nome.lower())
        if cerca and cerca not in nome.lower() and not any(cerca in a for a in sopr):
            continue
        out.append({"id": gid, "nome": nome, "soprannomi": sopr, "sfide": sfide.get(gid, 0),
                    "tornei": tornei.get(gid, 0), "collegato": gid in collegati})
    return out


def scheda(conn, gid: int) -> Esito:
    g = _giocatore(conn, gid)
    if not g:
        return _errore("Giocatore non trovato.")
    nome = g[1]
    creato = conn.execute("SELECT creato_il FROM giocatori WHERE id = ?", (gid,)).fetchone()[0]
    v = p = pari = n = 0
    for a1, a2, b1, b2, va, vb in conn.execute(
            "SELECT a1, a2, b1, b2, vinte_a, vinte_b FROM sfide WHERE annullata = 0 AND ? IN (a1,a2,b1,b2)", (gid,)):
        n += 1
        mie, loro = (va, vb) if gid in (a1, a2) else (vb, va)
        v, p, pari = v + (mie > loro), p + (mie < loro), pari + (mie == loro)
    anno = datetime.now().year
    elo = next((r for r in S.calcola_classifica(conn, anno) if r["nome"] == nome), None)
    tornei = S.tornei_giocatore(conn, nome)
    tg = conn.execute("SELECT user_id FROM giocatori_telegram WHERE giocatore_id = ?", (gid,)).fetchone()
    chiamate = None
    if tg and _tabella_esiste(conn, "utenti_privato"):
        row = conn.execute("SELECT raggiungibile FROM utenti_privato WHERE user_id = ?", (tg[0],)).fetchone()
        chiamate = bool(row[0]) if row else None
    return Esito(True, "", {
        "id": gid, "nome": nome, "soprannomi": [a for a in _alias(conn, gid) if a != nome.lower()],
        "creato_il": (creato or "")[:10], "sfide": {"n": n, "v": v, "p": p, "pari": pari},
        "elo": {"anno": anno, "elo": round(elo["elo"]), "g": elo["g"], "perc": round(elo["perc"])} if elo else None,
        "tornei": tornei["tornei"][:30], "n_tornei": len(tornei["tornei"]), "medaglie": tornei["medaglie"],
        "collegato": bool(tg), "chiamate": chiamate,
    })


# ======================= RINOMINA =======================

def rinomina(conn, gid: int, nuovo: str) -> Esito:
    g = _giocatore(conn, gid)
    if not g:
        return _errore("Giocatore non trovato.")
    nuovo = S.pulisci_nome(nuovo or "")
    if not nuovo:
        return _errore("Scrivi il nome nuovo.")
    if "-" in nuovo:
        return _errore("Il nome non può contenere «-» (separa i due giocatori di una coppia).")
    altro = S.cerca_giocatore(conn, nuovo)
    if altro and altro[0] != gid:
        return Esito(False, f"«{nuovo}» esiste già: se sono la stessa persona, uniscili.",
                     {"unisci_con": {"id": altro[0], "nome": altro[1]}})
    if nuovo == g[1]:
        return _errore("Il nome è già questo.")
    cambi = testi_da_riscrivere(conn, {gid: nuovo})
    blocco = _blocco_app_attiva(conn, cambi)
    if blocco:
        return _errore(blocco)
    lista = _applica_testi(conn, cambi)
    conn.execute("UPDATE giocatori SET nome = ? WHERE id = ?", (nuovo, gid))
    # il vecchio nome resta come soprannome (era già alias di se stesso)
    conn.execute("INSERT OR IGNORE INTO giocatori_alias (alias, giocatore_id) VALUES (?, ?)", (nuovo.lower(), gid))
    conn.commit()
    return Esito(True, f"✏️ «{g[1]}» ora si chiama «{nuovo}»." + _riga_testi(cambi),
                 {"lista_attiva": lista})


def _riga_testi(cambi: dict) -> str:
    n_sq, n_po = len(cambi["squadre"]), len(cambi["podi"])
    if not n_sq and not n_po:
        return ""
    return f"\nCorretti anche {n_sq} {'coppia' if n_sq == 1 else 'coppie'} nei tornei e {n_po} {'podio' if n_po == 1 else 'podi'}."


# ======================= UNISCI =======================

def esamina_unione(conn, doppione_id: int, giusto_id: int) -> Esito:
    """Anteprima: cosa si sposta e cosa impedisce l'unione."""
    d, g = _giocatore(conn, doppione_id), _giocatore(conn, giusto_id)
    if not d or not g:
        return _errore("Giocatore non trovato.")
    if d[0] == g[0]:
        return _errore("Sono già lo stesso giocatore.")
    conflitti = []
    sfida = conn.execute(
        "SELECT id FROM sfide WHERE annullata = 0 AND ? IN (a1,a2,b1,b2) AND ? IN (a1,a2,b1,b2)",
        (d[0], g[0])).fetchone()
    if sfida:
        conflitti.append(f"sono entrambi nella sfida n° {sfida[0]} (annullala o correggila prima)")
    # stesso torneo: due persone diverse, a meno che non sia un errore da sistemare prima
    gid_di = _risolutore(conn)
    presenze = {}
    for tid, nome in conn.execute("SELECT torneo_id, nome_squadra FROM squadre"):
        for n in S.dividi_coppia(nome or "") or []:
            if gid_di(n) in (d[0], g[0]):
                presenze.setdefault(tid, set()).add(gid_di(n))
    stesso = sorted(t for t, ids in presenze.items() if len(ids) == 2)
    if stesso:
        nomi = [r[0] for r in conn.execute(
            f"SELECT '#' || id || ' ' || nome FROM tornei WHERE id IN ({','.join('?' * len(stesso))})", stesso)]
        conflitti.append("giocano entrambi nello stesso torneo: " + ", ".join(nomi[:3]) +
                         " (sono due persone diverse? correggi prima le coppie)")
    cambi = testi_da_riscrivere(conn, {d[0]: g[1]})
    blocco = _blocco_app_attiva(conn, cambi)
    if blocco:
        conflitti.append(blocco)
    n_sfide = conn.execute("SELECT COUNT(*) FROM sfide WHERE annullata = 0 AND ? IN (a1,a2,b1,b2)",
                           (d[0],)).fetchone()[0]
    tg_d = conn.execute("SELECT 1 FROM giocatori_telegram WHERE giocatore_id = ?", (d[0],)).fetchone()
    tg_g = conn.execute("SELECT 1 FROM giocatori_telegram WHERE giocatore_id = ?", (g[0],)).fetchone()
    avvisi = []
    if tg_d and tg_g:
        avvisi.append(f"entrambi collegati con /sonoio: resta il collegamento di «{g[1]}», quello di «{d[1]}» va rifatto se serve")
    elif tg_d:
        avvisi.append(f"il collegamento /sonoio di «{d[1]}» passa a «{g[1]}»")
    return Esito(not conflitti, "", {
        "doppione": {"id": d[0], "nome": d[1], "soprannomi": [a for a in _alias(conn, d[0]) if a != d[1].lower()]},
        "giusto": {"id": g[0], "nome": g[1]},
        "sfide": n_sfide, "coppie": len(cambi["squadre"]), "podi": len(cambi["podi"]),
        "esempi": sorted({f"{v} → {n}" for _, _, v, n in cambi["squadre"]})[:5],
        "conflitti": conflitti, "avvisi": avvisi,
    })


def unisci(conn, doppione_id: int, giusto_id: int) -> Esito:
    """Il doppione sparisce: sfide, soprannomi, /sonoio e testi di tornei/podi passano al giusto."""
    esame = esamina_unione(conn, doppione_id, giusto_id)
    if not esame.ok:
        if esame.testo:
            return esame
        return _errore("Non posso unirli: " + "; ".join(esame.dati["conflitti"]) + ".", **esame.dati)
    did, gid = doppione_id, giusto_id
    dnome, gnome = esame.dati["doppione"]["nome"], esame.dati["giusto"]["nome"]
    cambi = testi_da_riscrivere(conn, {did: gnome})   # prima di spostare i soprannomi
    lista = _applica_testi(conn, cambi)
    for col in ("a1", "a2", "b1", "b2"):
        conn.execute(f"UPDATE sfide SET {col} = ? WHERE {col} = ?", (gid, did))
    if "per_conto" in [r[1] for r in conn.execute("PRAGMA table_info(sfide)")]:
        conn.execute("UPDATE sfide SET per_conto = ? WHERE per_conto = ?", (gid, did))
    conn.execute("UPDATE giocatori_alias SET giocatore_id = ? WHERE giocatore_id = ?", (gid, did))
    conn.execute("UPDATE OR IGNORE giocatori_telegram SET giocatore_id = ? WHERE giocatore_id = ?", (gid, did))
    conn.execute("DELETE FROM giocatori_telegram WHERE giocatore_id = ?", (did,))
    conn.execute("DELETE FROM giocatori_non_doppioni WHERE a = ? OR b = ?", (did, did))
    conn.execute("DELETE FROM giocatori WHERE id = ?", (did,))
    conn.commit()
    return Esito(True, f"🔗 «{dnome}» unito a «{gnome}» ({esame.dati['sfide']} sfide spostate)." + _riga_testi(cambi),
                 {"lista_attiva": lista})


# ======================= SOPRANNOMI, ELIMINA =======================

def aggiungi_soprannome(conn, gid: int, soprannome: str) -> Esito:
    errore = S.aggiungi_soprannome(conn, soprannome, gid)
    if errore:
        altro = S.cerca_giocatore(conn, soprannome)
        if altro and altro[0] != gid:   # è un altro giocatore: allora va unito, non aggiunto
            return Esito(False, f"«{altro[1]}» è già un giocatore: se è la stessa persona, uniscili.",
                         {"unisci_con": {"id": altro[0], "nome": altro[1]}})
        return _errore(errore)
    conn.commit()
    return Esito(True, f"➕ «{S.pulisci_nome(soprannome)}» ora è un soprannome di «{_giocatore(conn, gid)[1]}».")


def togli_soprannome(conn, gid: int, soprannome: str) -> Esito:
    g = _giocatore(conn, gid)
    alias = (soprannome or "").strip().lower()
    if not g:
        return _errore("Giocatore non trovato.")
    if alias == g[1].lower():
        return _errore("È il nome principale: per cambiarlo usa Rinomina.")
    if not conn.execute("SELECT 1 FROM giocatori_alias WHERE alias = ? AND giocatore_id = ?", (alias, gid)).fetchone():
        return _errore("Soprannome non trovato.")
    conn.execute("DELETE FROM giocatori_alias WHERE alias = ?", (alias,))
    conn.commit()
    return Esito(True, f"✂️ «{alias}» non è più un soprannome di «{g[1]}».\n"
                       "Tornei o podi scritti con quel nome non verranno più contati a lui.")


def elimina(conn, gid: int) -> Esito:
    """Solo giocatori senza sfide né tornei (refusi)."""
    g = _giocatore(conn, gid)
    if not g:
        return _errore("Giocatore non trovato.")
    sfide, tornei = _conteggi(conn)
    if sfide.get(gid) or tornei.get(gid):
        return _errore(f"«{g[1]}» ha {sfide.get(gid, 0)} sfide e {tornei.get(gid, 0)} tornei: "
                       "non si elimina. Se è un doppione, uniscilo al giocatore giusto.")
    conn.execute("DELETE FROM giocatori_alias WHERE giocatore_id = ?", (gid,))
    conn.execute("DELETE FROM giocatori_telegram WHERE giocatore_id = ?", (gid,))
    conn.execute("DELETE FROM giocatori_non_doppioni WHERE a = ? OR b = ?", (gid, gid))
    conn.execute("DELETE FROM giocatori WHERE id = ?", (gid,))
    conn.commit()
    return Esito(True, f"🗑 «{g[1]}» eliminato dall'anagrafica.")


# ======================= POSSIBILI DOPPIONI =======================

def _norm(nome: str) -> str:
    s = unicodedata.normalize("NFKD", nome.lower())
    s = "".join(c for c in s if not unicodedata.combining(c))
    return " ".join(s.replace(".", " ").replace("'", " ").split())


def _motivo(xa: str, xb: str) -> str | None:
    """Perché due nomi (già normalizzati) sembrano la stessa persona, o None."""
    if xa == xb:
        return "stesso nome (maiuscole/accenti)"
    pa, pb = xa.split(), xb.split()
    if pa and pb and pa[0] == pb[0] and (len(pa) == 1 or len(pb) == 1):
        return "stesso nome, uno con iniziale/cognome (omonimi?)"
    if min(len(xa), len(xb)) >= 4 and difflib.SequenceMatcher(None, xa, xb).ratio() >= 0.8:
        return "nomi molto simili (refuso?)"
    if (len(pa) == 1 or len(pb) == 1) and min(len(pa[0]), len(pb[0])) >= 4 \
            and difflib.SequenceMatcher(None, pa[0], pb[0]).ratio() >= 0.85:
        return "nome simile, uno con iniziale/cognome (refuso?)"
    return None


def simili_a(conn, gid: int) -> list[tuple[str, str]]:
    """Giocatori dal nome simile a quello di gid: [(nome, motivo)], esclusi i «sono diversi»."""
    g = _giocatore(conn, gid)
    if not g:
        return []
    ignorati = {b if a == gid else a for a, b in conn.execute(
        "SELECT a, b FROM giocatori_non_doppioni WHERE a = ? OR b = ?", (gid, gid))}
    x = _norm(g[1])
    out = []
    for oid, nome in conn.execute("SELECT id, nome FROM giocatori WHERE id != ?", (gid,)):
        if oid not in ignorati:
            m = _motivo(x, _norm(nome))
            if m:
                out.append((nome, m))
    return sorted(out, key=lambda t: t[0].lower())


def ultimo_id(conn) -> int:
    """Da chiamare prima di un'iscrizione/sfida: i giocatori con id più alto sono quelli nuovi."""
    crea_tabelle(conn)
    return conn.execute("SELECT COALESCE(MAX(id), 0) FROM giocatori").fetchone()[0]


def avviso_nuovi_simili(conn, prima_id: int, chi: str, dove: str) -> str | None:
    """Testo per gli admin se i giocatori creati dopo prima_id somigliano a uno già esistente."""
    righe = []
    for gid, nome in conn.execute("SELECT id, nome FROM giocatori WHERE id > ? ORDER BY id", (prima_id,)).fetchall():
        simili = simili_a(conn, gid)
        if simili:
            righe.append(f"• «{nome}» — forse è " + " o ".join(f"«{n}»" for n, _ in simili[:3]) +
                         f"? ({simili[0][1]})")
    if not righe:
        return None
    return (f"⚠️ Nuovo giocatore da {dove} ({chi}):\n" + "\n".join(righe) +
            "\nSe è la stessa persona: Mini App → Tornei → Giocatori → Possibili doppioni → «Unisci…».")


async def segnala_nuovi_simili(bot, conn, prima_id: int, chi: str, dove: str, salta: int | None = None) -> str | None:
    """Manda l'avviso in privato agli admin (tranne `salta`, che di solito lo vede già a schermo).
    Ritorna il testo (o None). Mai un errore: l'iscrizione o la sfida è già fatta."""
    try:
        from config import ADMIN_IDS
        testo = avviso_nuovi_simili(conn, prima_id, chi, dove)
        if testo and bot is not None:
            for aid in ADMIN_IDS:
                if aid != salta:
                    try:
                        await bot.send_message(chat_id=aid, text=testo)
                    except Exception:
                        pass   # admin che non ha mai scritto al bot
        return testo
    except Exception:
        return None


def possibili_doppioni(conn, quanti: int = 30) -> list[dict]:
    """Coppie di giocatori dal nome simile che non hanno mai giocato insieme o contro
    (nella stessa sfida o nello stesso torneo): candidati da unire."""
    giocatori = conn.execute("SELECT id, nome FROM giocatori").fetchall()
    insieme = set()
    for row in conn.execute("SELECT a1, a2, b1, b2 FROM sfide WHERE annullata = 0"):
        ids = sorted(set(row))
        insieme.update((x, y) for i, x in enumerate(ids) for y in ids[i + 1:])
    gid_di = _risolutore(conn)
    per_torneo = {}
    for tid, nome in conn.execute("SELECT torneo_id, nome_squadra FROM squadre"):
        for n in S.dividi_coppia(nome or "") or []:
            if gid_di(n):
                per_torneo.setdefault(tid, set()).add(gid_di(n))
    for ids in per_torneo.values():
        ids = sorted(ids)
        insieme.update((x, y) for i, x in enumerate(ids) for y in ids[i + 1:])
    ignorati = {(a, b) for a, b in conn.execute("SELECT a, b FROM giocatori_non_doppioni")}
    sfide, tornei = _conteggi(conn)
    out = []
    norm = [(gid, nome, _norm(nome)) for gid, nome in giocatori]
    for i, (ga, na, xa) in enumerate(norm):
        for gb, nb, xb in norm[i + 1:]:
            coppia = (min(ga, gb), max(ga, gb))
            if coppia in insieme or coppia in ignorati:
                continue
            motivo = _motivo(xa, xb)
            if motivo:
                info = lambda g, n: {"id": g, "nome": n, "sfide": sfide.get(g, 0), "tornei": tornei.get(g, 0)}
                # proposto come «giusto» chi ha più dati
                a, b = info(ga, na), info(gb, nb)
                if (b["sfide"] + b["tornei"], len(nb)) > (a["sfide"] + a["tornei"], len(na)):
                    a, b = b, a
                out.append({"giusto": a, "doppione": b, "motivo": motivo})
    out.sort(key=lambda x: (not x["motivo"].startswith("stesso nome ("), x["giusto"]["nome"].lower()))
    return out[:quanti]


def non_doppioni(conn, a: int, b: int) -> Esito:
    if not _giocatore(conn, a) or not _giocatore(conn, b) or a == b:
        return _errore("Giocatori non validi.")
    conn.execute("INSERT OR IGNORE INTO giocatori_non_doppioni (a, b) VALUES (?, ?)", (min(a, b), max(a, b)))
    conn.commit()
    return Esito(True, "👍 Segnati come persone diverse: non li propongo più.")
