"""Test del foglio grafico della lista squadre: disegno, didascalia, ripieghi.
python3 test_foglio.py"""
import asyncio
import io
import os
import tempfile
from datetime import date

os.environ["BOT_TOKEN"] = "123:prova"
os.environ["ADMIN_IDS"] = "1"
os.environ["DB_PATH"] = os.path.join(tempfile.mkdtemp(), "foglio.db")

from PIL import Image  # noqa: E402
from telegram.error import BadRequest, TimedOut  # noqa: E402

import chat_telegram as C  # noqa: E402
import logica_tornei as L  # noqa: E402
import statistiche  # noqa: E402
from database import db_connect, get_torneo_attivo  # noqa: E402
from foglio_squadre import genera_foglio  # noqa: E402

G = -100


class Bot:
    username = "BotProva"

    def __init__(self):
        self.vivi, self.n, self.errore, self.metodi = {}, 0, None, []

    async def _nuovo(self, tipo, testo):
        await asyncio.sleep(0)
        self.n += 1
        self.vivi[self.n] = (tipo, testo)
        return type("M", (), {"message_id": self.n})()

    async def send_photo(self, chat_id, photo, caption, **k):
        if self.errore:
            raise self.errore
        return await self._nuovo("foto", caption)

    async def send_message(self, chat_id, text, **k):
        return await self._nuovo("testo", text)

    async def delete_message(self, chat_id, message_id):
        self.vivi.pop(message_id)

    async def edit_message_media(self, chat_id, message_id, media, **k):
        assert self.vivi[message_id][0] == "foto"
        self.vivi[message_id] = ("foto", media.caption)

    async def edit_message_text(self, chat_id, message_id, text, **k):
        assert self.vivi[message_id][0] == "testo"
        self.vivi[message_id] = ("testo", text)


def disegno():
    lungo = "Massimiliano Bartolomeo-Alessandro Bianchini della Rovere"
    for massimo in (4, 5, 16):                                 # posti liberi, e più iscritte del massimo
        for n in (0, 1, massimo, massimo + 3):
            assert genera_foglio("Prova", ["Aa-Bb"] * n, massimo, False)
    for n in (0, 1, 6, 7, 16, 31, 32):
        for d in (None, date(2026, 12, 26)):
            b = genera_foglio("26/12 5X Volo + Rollerball + Tradizionale", [lungo] * n, 32, n >= 8, d)
            assert Image.open(io.BytesIO(b)).size == (1240, 1754) and len(b) < 5_000_000


async def main():
    disegno()
    conn = db_connect()
    statistiche.crea_tabelle(conn)
    bot = Bot()
    tid, nome = get_torneo_attivo(conn)
    await C.sostituisci_lista(bot, conn, G)                    # nessuna coppia: solo testo
    assert list(bot.vivi.values())[0][0] == "testo"

    # didascalia: conteggio sempre, conferma solo dalla soglia, mai comandi
    for i in range(7):
        assert L.iscrivi_coppia(conn, 1, "andrea", f"Aa{i}-Bb{i}", True).ok
    await C.sostituisci_lista(bot, conn, G)
    (tipo, testo), = bot.vivi.values()
    assert tipo == "foto" and "Totale: 7/18" in testo and "confermato" not in testo, testo
    L.iscrivi_coppia(conn, 1, "andrea", "Aa7-Bb7", True)
    await C.aggiorna_lista_gruppo(bot, conn, G)                # correzione silenziosa della foto
    (tipo, testo), = bot.vivi.values()
    assert "8. Aa7-Bb7" in testo and "Totale: 8/18" in testo and "Torneo confermato! Raggiunte 8" in testo, testo
    assert "/iscrivi" not in testo and "andrea" not in testo and L.dati_foglio(conn, tid, nome)[0]["confermato"]

    # due pubblicazioni insieme: resta una lista sola
    await asyncio.gather(*(C.sostituisci_lista(bot, conn, G) for _ in range(3)))
    assert len(bot.vivi) == 1

    # foto rifiutata: esce il testo, e la correzione usa il testo
    bot.errore = BadRequest("not enough rights to send photos")
    await C.sostituisci_lista(bot, conn, G)
    assert [t for t, _ in bot.vivi.values()] == ["testo"]
    L.imposta_max_coppie(conn, "20")
    await C.aggiorna_lista_gruppo(bot, conn, G)
    assert "Totale: 8/20" in list(bot.vivi.values())[0][1]
    bot.errore = TimedOut()                                    # forse è uscita: niente doppione
    try:
        await C.sostituisci_lista(bot, conn, G)
        raise AssertionError("TimedOut ignorato")
    except TimedOut:
        assert len(bot.vivi) == 1

    # nomi lunghissimi: didascalia entro il limite Telegram, conteggio e conferma restano
    conn.execute("UPDATE squadre SET nome_squadra = nome_squadra || ?", ("x" * 150,))
    testo = L.dati_foglio(conn, tid, nome)[1]
    assert len(testo) <= 1024 and "Totale: 8/20" in testo and "confermato" in testo
    print("test_foglio: tutto OK")


asyncio.run(main())
