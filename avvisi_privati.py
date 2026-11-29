"""Chiamate in privato senza far premere «Avvia» a inizio torneo.

Telegram non dice se un utente ha avviato il bot: qui teniamo una tabella
`utenti_privato` (user_id -> raggiungibile sì/no) aggiornata da:
  - /start in privato (anche /start chiamate dal bottone «🔔 Avvisami quando gioco»
    sotto la lista squadre e la locandina, e dopo /sonoio nel gruppo);
  - permesso dato nella Mini App (popup requestWriteAccess all'iscrizione);
  - ogni messaggio privato riuscito (sì) o rifiutato da Telegram (no).
Chi non è in tabella si prova una volta con un'azione invisibile («sta scrivendo…»).
Il pannello admin mostra 🔔/🔕 per giocatore (`copertura`).
"""
from __future__ import annotations

from datetime import datetime, timedelta

import statistiche

RIPROVA_NO_MIN = 10   # un "no" si riverifica dopo 10 minuti (magari nel frattempo ha premuto Avvia)
START_CHIAMATE = "chiamate"   # t.me/<bot>?start=chiamate


def crea_tabella(conn) -> None:
    conn.execute("""
        CREATE TABLE IF NOT EXISTS utenti_privato (
            user_id INTEGER PRIMARY KEY, ok INTEGER NOT NULL, aggiornato_il TEXT
        )
    """)


def segna(conn, user_id: int | None, ok: bool) -> None:
    if user_id is None:
        return
    crea_tabella(conn)
    conn.execute("INSERT INTO utenti_privato VALUES (?, ?, ?) ON CONFLICT(user_id) DO UPDATE "
                 "SET ok = excluded.ok, aggiornato_il = excluded.aggiornato_il",
                 (user_id, int(ok), datetime.now().isoformat()))
    conn.commit()


def link_chiamate(nome_bot: str) -> str:
    return f"https://t.me/{nome_bot}?start={START_CHIAMATE}"


async def raggiungibile(bot, conn, user_id: int) -> bool:
    """Sì/no dalla tabella; se manca o è un "no" vecchio, prova dal vivo e salva."""
    crea_tabella(conn)
    r = conn.execute("SELECT ok, aggiornato_il FROM utenti_privato WHERE user_id = ?", (user_id,)).fetchone()
    if r and (r[0] or datetime.now() - datetime.fromisoformat(r[1]) < timedelta(minutes=RIPROVA_NO_MIN)):
        return bool(r[0])
    if bot is None:
        return bool(r and r[0])
    try:
        await bot.send_chat_action(chat_id=user_id, action="typing")
        ok = True
    except Exception:
        ok = False
    segna(conn, user_id, ok)
    return ok


async def copertura(bot, conn, torneo_id: int, is_admin) -> dict:
    """Per il pannello: coppia -> {"giocatori": [[nome, "si"|"no"|"nessuno"]], "iscritto_da": bool}.
    "si" = collegato con /sonoio e raggiungibile; "no" = collegato ma non raggiungibile;
    "nessuno" = nessun account collegato. "iscritto_da" = chi l'ha iscritta (non admin)
    riceve le chiamate: la coppia è avvisata anche se i giocatori non sono collegati."""
    collegati = dict(conn.execute("SELECT giocatore_id, user_id FROM giocatori_telegram").fetchall())
    righe = conn.execute("SELECT nome_squadra, user_id FROM squadre WHERE torneo_id = ? ORDER BY id",
                         (torneo_id,)).fetchall()
    cache: dict[int, bool] = {}

    async def ok(uid):
        if uid not in cache:
            cache[uid] = await raggiungibile(bot, conn, uid)
        return cache[uid]

    out = {}
    for coppia, isc in righe:
        gioc = []
        for g in statistiche.dividi_coppia(coppia) or [coppia]:
            row = statistiche.cerca_giocatore(conn, g)
            uid = collegati.get(row[0]) if row else None
            gioc.append([g, "nessuno" if uid is None else ("si" if await ok(uid) else "no")])
        da = isc is not None and not is_admin(isc) and await ok(isc)
        out[coppia] = {"giocatori": gioc, "iscritto_da": bool(da)}
    return out
