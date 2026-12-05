"""Riprova automatica quando Telegram non è raggiungibile (es. httpx.ConnectError).

Si riprova solo se la connessione non è proprio partita: in quel caso il messaggio
di sicuro non è arrivato nel gruppo, quindi riprovare non crea doppioni.
Un TimedOut invece NON si riprova (il messaggio potrebbe essere già uscito).
"""

from __future__ import annotations

import asyncio
import logging
from datetime import timedelta

from telegram.error import NetworkError, TimedOut

log = logging.getLogger("bot.riprova")

ATTESE_SUBITO = (3, 10, 30)          # secondi, tentativi immediati dentro la stessa azione
ATTESE_JOB = (2, 5, 10, 15)          # minuti, nuovi giri dei lavori programmati


def errore_di_connessione(e: BaseException) -> bool:
    return isinstance(e, NetworkError) and not isinstance(e, TimedOut) and "ConnectError" in str(e)


async def con_riprova(fn, *args, attese=ATTESE_SUBITO, **kwargs):
    """Chiama fn(*args, **kwargs); se Telegram non è raggiungibile riprova dopo 3, 10 e 30 s."""
    for i, attesa in enumerate((0, *attese)):
        if attesa:
            await asyncio.sleep(attesa)
        try:
            return await fn(*args, **kwargs)
        except Exception as e:
            if not errore_di_connessione(e) or i == len(attese):
                raise
            log.warning("Telegram non raggiungibile (%s): riprovo tra %s s", e, attese[i])


def job_con_riprova(callback, nome: str, admin_ids=()):
    """Avvolge un lavoro programmato (sondaggio, classifica, backup): se fallisce perché
    Telegram non è raggiungibile, lo rimette in coda dopo 2, 5, 10 e 15 minuti;
    se non riesce nemmeno così avvisa gli admin."""

    async def avvolto(context):
        job = getattr(context, "job", None)
        tentativo = job.data if job is not None and isinstance(job.data, int) else 0
        try:
            await callback(context)
            if tentativo:
                log.info("%s riuscito al tentativo %s", nome, tentativo + 1)
        except Exception as e:
            if not errore_di_connessione(e):
                log.exception("%s non riuscito", nome)
                raise
            if tentativo < len(ATTESE_JOB):
                minuti = ATTESE_JOB[tentativo]
                log.warning("%s non riuscito (%s): riprovo tra %s min", nome, e, minuti)
                context.job_queue.run_once(avvolto, when=timedelta(minutes=minuti),
                                           data=tentativo + 1, name=f"{nome}_riprova")
                return
            log.error("%s non riuscito dopo %s tentativi (%s)", nome, tentativo + 1, e)
            for admin in admin_ids:
                try:
                    await context.bot.send_message(
                        admin, f"⚠️ {nome}: non riuscito, Telegram non raggiungibile ({e}). Fallo a mano.")
                except Exception:
                    pass

    avvolto.__name__ = getattr(callback, "__name__", nome)
    return avvolto
