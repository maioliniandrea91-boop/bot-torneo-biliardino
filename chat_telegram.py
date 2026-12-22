"""Aiuti per scrivere in Telegram tenendo pulita la chat del gruppo:
una sola lista squadre "viva", comandi cancellati, avvisi che spariscono."""
import asyncio
import logging

from telegram import InputMediaPhoto, Update
from telegram.error import BadRequest, Forbidden
from telegram.ext import ContextTypes

from database import get_torneo_attivo, scrivi_stato, leggi_stato
from foglio_squadre import genera_foglio
from logica_tornei import conta_squadre, dati_foglio, testo_squadre
from statistiche import bottone_iscrizione

log = logging.getLogger(__name__)
_blocco_lista = asyncio.Lock()
SECONDI_MSG_TEMPORANEI = 20  # avvisi/errori nel gruppo spariscono dopo 20 s


def in_gruppo(update: Update) -> bool:
    return update.effective_chat.type in ("group", "supergroup")


async def cancella_comando(update: Update):
    """Nel gruppo cancella il messaggio con cui l'utente ha lanciato il comando.
    Serve che il bot sia admin del gruppo col permesso 'Elimina messaggi'."""
    if in_gruppo(update):
        try:
            await update.message.delete()
        except Exception:
            pass  # permesso mancante o messaggio già cancellato


async def _elimina_job(context: ContextTypes.DEFAULT_TYPE):
    chat_id, msg_id = context.job.data
    try:
        await context.bot.delete_message(chat_id=chat_id, message_id=msg_id)
    except Exception:
        pass


async def rispondi(update: Update, context: ContextTypes.DEFAULT_TYPE, testo: str,
                   reply_markup=None, secondi: int = SECONDI_MSG_TEMPORANEI):
    """Risposta breve (errori, avvisi): in privato resta, nel gruppo sparisce
    da sola dopo `secondi` insieme al comando dell'utente."""
    chat_id = update.effective_chat.id
    extra = {"reply_markup": reply_markup} if reply_markup else {}
    msg = await context.bot.send_message(chat_id=chat_id, text=testo, **extra)
    if in_gruppo(update):
        await cancella_comando(update)
        context.job_queue.run_once(
            _elimina_job, secondi, data=(chat_id, msg.message_id)
        )


async def _foglio(dati: dict) -> bytes | None:
    """Foglio A4 della lista, disegnato fuori dal ciclo del bot (~0,3 s).
    Se il disegno non riesce: None, e la lista esce come solo testo."""
    try:
        return await asyncio.to_thread(genera_foglio, **dati)
    except Exception:
        log.exception("Foglio squadre non disegnato: lista solo testo")
        return None


async def sostituisci_lista(bot, conn, chat_id: int):
    """Invia la lista aggiornata (foglio A4 + lista in didascalia) e cancella la
    precedente in quella chat: resta sempre UNA sola lista. Prima invia la nuova,
    poi toglie la vecchia (se qualcosa va storto, la lista non sparisce mai del tutto)."""
    async with _blocco_lista:      # due iscrizioni insieme: in fondo resta sempre la lista più fresca
        torneo_id, nome_torneo = get_torneo_attivo(conn)
        extra = {"reply_markup": tasti} if (tasti := bottone_iscrizione(bot)) else {}
        nuovo, foto = None, None
        if conta_squadre(conn, torneo_id):
            dati, testo = dati_foglio(conn, torneo_id, nome_torneo)
            foto = await _foglio(dati)
        else:
            testo = testo_squadre(conn, torneo_id, nome_torneo)
        if foto:
            try:
                nuovo = await bot.send_photo(chat_id=chat_id, photo=foto, caption=testo, **extra)
            except (BadRequest, Forbidden):    # foto rifiutata (es. permessi del gruppo): solo testo
                log.exception("Foglio squadre rifiutato da Telegram: lista solo testo")
                foto = None
        if nuovo is None:
            nuovo = await bot.send_message(chat_id=chat_id, text=testo, **extra)
        chiave = f"lista_msg_{chat_id}"
        vecchio = leggi_stato(conn, chiave)
        if vecchio is not None:
            try:
                await bot.delete_message(chat_id=chat_id, message_id=int(vecchio))
            except Exception:
                pass  # già cancellata a mano o troppo vecchia (>48h): pazienza
        scrivi_stato(conn, chiave, str(nuovo.message_id))
        scrivi_stato(conn, f"lista_foto_{chat_id}", str(nuovo.message_id) if foto else "")
    await _allinea_locandina(bot, conn, chat_id)


async def _allinea_locandina(bot, conn, chat_id: int):
    """La locandina nel gruppo segue la lista: stessa riga «Iscritte X/max»."""
    from comando_locandina import aggiorna_posti_locandina   # qui: evita giri di import
    try:
        await aggiorna_posti_locandina(bot, conn, chat_id)
    except Exception:
        pass


async def pubblica_lista(update: Update, context: ContextTypes.DEFAULT_TYPE, conn,
                         torneo_id: int, nome_torneo: str, intestazione: str = ""):
    """Lista dopo un comando: nel gruppo sostituisce la precedente e cancella il
    comando dell'utente; in privato risponde col testo e l'esito (`intestazione`)."""
    if not in_gruppo(update):
        testo = testo_squadre(conn, torneo_id, nome_torneo)
        if intestazione:
            testo = f"{intestazione}\n\n{testo}"
        await context.bot.send_message(chat_id=update.effective_chat.id, text=testo)
        return
    await sostituisci_lista(context.bot, conn, update.effective_chat.id)
    await cancella_comando(update)


async def pubblica_lista_gruppo(bot, conn, chat_id: int):
    """Dalla Mini App: lista nuova in fondo al gruppo (la vecchia viene tolta),
    come dopo un /iscrivi scritto nel gruppo. Niente «chi ha fatto cosa»."""
    await sostituisci_lista(bot, conn, chat_id)


async def ripubblica_lista_gruppo(bot, conn, chat_id: int):
    """Chiamata dalla ripubblicazione della locandina: rimette la lista sotto
    la locandina, togliendo la precedente. Se non c'è nessuna iscritta, salta."""
    torneo_id, _ = get_torneo_attivo(conn)
    if conta_squadre(conn, torneo_id):
        await sostituisci_lista(bot, conn, chat_id)


async def aggiorna_lista_gruppo(bot, conn, chat_id: int):
    """Corregge in silenzio la lista già nel gruppo (es. dopo /maxcoppie), senza
    mandare un messaggio nuovo. Se non c'è o non si può modificare, pazienza."""
    await _allinea_locandina(bot, conn, chat_id)   # es. /maxcoppie o soglia: cambia anche la locandina
    async with _blocco_lista:
        msg_id = leggi_stato(conn, f"lista_msg_{chat_id}")
        torneo_id, nome_torneo = get_torneo_attivo(conn)
        if msg_id is None or not conta_squadre(conn, torneo_id):
            return
        dati, testo = dati_foglio(conn, torneo_id, nome_torneo)
        dove = {"chat_id": chat_id, "message_id": int(msg_id),
                "reply_markup": bottone_iscrizione(bot)}   # senza, Telegram toglie il bottone
        try:
            if leggi_stato(conn, f"lista_foto_{chat_id}") != msg_id:   # lista solo testo
                await bot.edit_message_text(text=testo, **dove)
            elif (foto := await _foglio(dati)):
                await bot.edit_message_media(media=InputMediaPhoto(foto, caption=testo), **dove)
            else:
                await bot.edit_message_caption(caption=testo, **dove)
        except Exception:
            pass  # lista cancellata a mano, troppo vecchia o identica
