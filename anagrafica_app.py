"""Sotto-scheda «Giocatori» del pannello Tornei (solo admin): anagrafica.

API (stessa autenticazione e controllo admin del pannello):
  GET  /api/pannello/giocatori?cerca=...     elenco + possibili doppioni
  POST /api/pannello/giocatori {"azione": ...}
       scheda | rinomina | esamina_unione | unisci | soprannome_piu | soprannome_meno
       | elimina | non_doppioni
La logica sta in anagrafica.py (la usano anche /rinominagiocatore e /unisci).
"""
from __future__ import annotations

from aiohttp import web

import anagrafica as A
import pannello


def _db():
    conn = pannello._db()
    A.crea_tabelle(conn)
    return conn


def _id(d, chiave="id") -> int | None:
    v = str(d.get(chiave, "")).strip()
    return int(v) if v.isdigit() else None


async def h_elenco(req):
    pannello._admin(req)
    conn = _db()
    cerca = req.query.get("cerca", "")[:60]
    return web.json_response({"giocatori": A.elenco(conn, cerca), "doppioni": A.possibili_doppioni(conn)},
                             headers={"Cache-Control": "no-store"})


async def h_azione(req):
    pannello._admin(req)
    try:
        d = await req.json()
    except ValueError:
        return pannello._json(False, "Richiesta non valida", 400)
    conn = _db()
    az = d.get("azione")
    gid = _id(d)

    if az in ("esamina_unione", "unisci"):
        did, giusto = _id(d, "doppione"), _id(d, "giusto")
        if did is None or giusto is None:
            return pannello._json(False, "Scegli i due giocatori.", 400)
        if az == "esamina_unione":
            e = A.esamina_unione(conn, did, giusto)
            if e.testo:   # giocatore non trovato / stesso giocatore
                return pannello._json(False, e.testo)
            return pannello._json(True, "", esame=e.dati)
        e = A.unisci(conn, did, giusto)
    elif az == "non_doppioni":
        e = A.non_doppioni(conn, _id(d, "a") or 0, _id(d, "b") or 0)
    elif gid is None:
        return pannello._json(False, "Giocatore non valido", 400)
    elif az == "scheda":
        e = A.scheda(conn, gid)
        return pannello._json(e.ok, e.testo, scheda=e.dati) if e.ok else pannello._json(False, e.testo)
    elif az == "rinomina":
        e = A.rinomina(conn, gid, str(d.get("nome", ""))[:40])
    elif az == "soprannome_piu":
        e = A.aggiungi_soprannome(conn, gid, str(d.get("soprannome", ""))[:40])
    elif az == "soprannome_meno":
        e = A.togli_soprannome(conn, gid, str(d.get("soprannome", "")))
    elif az == "elimina":
        e = A.elimina(conn, gid)
    else:
        return pannello._json(False, "Azione sconosciuta", 400)

    if not e.ok:
        return pannello._json(False, e.testo, **{k: v for k, v in e.dati.items() if k == "unisci_con"})
    if e.dati.get("lista_attiva"):   # nome cambiato nella lista del torneo attivo: correzione silenziosa
        try:
            await pannello._lista_silenziosa(req, conn)
        except Exception:
            pass
    return pannello._json(True, e.testo)


def aggiungi_rotte(app: web.Application) -> None:
    """Dopo pannello.aggiungi_rotte (usa il suo controllo admin)."""
    app.router.add_get("/api/pannello/giocatori", h_elenco)
    app.router.add_post("/api/pannello/giocatori", h_azione)
