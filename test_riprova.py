"""Prova delle riprove quando Telegram non risponde (httpx.ConnectError):
python3 test_riprova.py  (database temporaneo, Telegram finto, attese azzerate)"""
import asyncio
import os
import tempfile
from datetime import date, datetime, timedelta

CARTELLA = tempfile.mkdtemp()
os.environ["BOT_TOKEN"] = "123:prova"
os.environ["ADMIN_IDS"] = "1"
os.environ["DB_PATH"] = os.path.join(CARTELLA, "riprova.db")

from telegram.error import BadRequest, NetworkError, TimedOut  # noqa: E402

import comando_locandina as C  # noqa: E402
import riprova as R  # noqa: E402
from config import CHIAVE_CHAT_GIOCO_LIBERO, is_admin  # noqa: E402
from database import db_connect, scrivi_stato  # noqa: E402

GRUPPO, ADMIN = -100, 1
R.ATTESE_SUBITO = (0, 0, 0)          # niente attese vere nel test
ERR = NetworkError("httpx.ConnectError: ")


async def _con_riprova_veloce(fn, *a, **k):
    return await R.con_riprova(fn, *a, attese=(0, 0, 0), **k)
C.con_riprova = _con_riprova_veloce


class Msg:
    def __init__(self, mid):
        self.message_id = mid


class BotFinto:
    username = None

    def __init__(self, fallimenti=0, cancella_ok=True):
        self.fallimenti, self.cancella_ok = fallimenti, cancella_ok
        self.foto, self.privati, self.cancellati, self.mid = [], [], [], 500

    async def send_photo(self, chat_id, photo, caption, **k):
        if self.fallimenti:
            self.fallimenti -= 1
            raise ERR
        self.mid += 1
        self.foto.append((chat_id, caption))
        return Msg(self.mid)

    async def send_message(self, chat_id, text, **k):
        self.privati.append((chat_id, text))
        return Msg(1)

    async def delete_message(self, chat_id, message_id):
        if not self.cancella_ok:
            raise BadRequest("Message can't be deleted")
        self.cancellati.append(message_id)


class Job:
    def __init__(self, data):
        self.data = data


class JobQueue:
    def __init__(self):
        self.lavori = []

    def run_once(self, f, when, data=None, name=None):
        self.lavori.append((name, when, data))

    def get_jobs_by_name(self, name):
        return []


class Ctx:
    def __init__(self, bot, data):
        self.bot, self.job, self.job_queue = bot, Job(data), JobQueue()


def prepara():
    C._db_connect = db_connect
    C._chiave_gruppo, C._admin_ids, C._is_admin = CHIAVE_CHAT_GIOCO_LIBERO, {ADMIN}, is_admin
    conn = C._conn()
    for t in ("locandine", "squadre", "tornei"):
        conn.execute(f"DELETE FROM {t}")
    scrivi_stato(conn, CHIAVE_CHAT_GIOCO_LIBERO, str(GRUPPO))
    scrivi_stato(conn, "aperte", "1")
    tid = conn.execute("INSERT INTO tornei (nome, chiuso, creato_il) VALUES ('11/12 Volo', 0, ?)", (datetime.now().isoformat(),)).lastrowid
    giorno = (date.today() + timedelta(days=6)).isoformat()
    lid = conn.execute(
        "INSERT INTO locandine (file_id, didascalia, stato, creato_il, data_torneo, ora_torneo, ripeti, "
        "msg_gruppo, torneo_ref, prossimo_repost) VALUES ('F', 'Torneo', 'pubblicata', ?, ?, '21:30', 1, 400, ?, ?)",
        (datetime.now().isoformat(), giorno, tid, datetime.now(C.FUSO).isoformat())).lastrowid
    conn.commit()
    C._falliti_repost.clear()
    return lid


async def scenario():
    assert C.INTERVALLO_REPOST == timedelta(hours=47)

    # 1) Telegram giù per un attimo: i tentativi immediati bastano, nessun avviso
    lid = prepara()
    bot = BotFinto(fallimenti=2)
    ctx = Ctx(bot, lid)
    await C._job_repost(ctx)
    assert len(bot.foto) == 1 and 400 in bot.cancellati, (bot.foto, bot.cancellati)
    assert not bot.privati, bot.privati
    prossimo = [w for n, w, _ in ctx.job_queue.lavori if n == f"repost_{lid}"][-1]
    assert timedelta(hours=46, minutes=59) < prossimo - datetime.now(C.FUSO) <= timedelta(hours=47)
    print("OK riprova immediata")

    # 2) Telegram giù a lungo: nuovo giro dopo 2, poi 5, poi 10, poi 15 minuti; un solo avviso
    lid = prepara()
    bot = BotFinto(fallimenti=4 * 5)
    attese = []
    for _ in range(5):
        ctx = Ctx(bot, lid)
        await C._job_repost(ctx)
        n, w, _ = ctx.job_queue.lavori[-1]
        attese.append(round((w - datetime.now(C.FUSO)).total_seconds() / 60))
    assert attese == [2, 5, 10, 15, 15], attese
    assert len(bot.privati) == 1 and "Riprovo tra 2 minuti" in bot.privati[0][1], bot.privati
    assert not bot.foto
    # poi Telegram torna: pubblicata, avviso "al tentativo 6", post vecchio tolto
    bot.fallimenti = 0
    await C._job_repost(Ctx(bot, lid))
    assert len(bot.foto) == 1 and 400 in bot.cancellati
    assert "al tentativo 6" in bot.privati[-1][1], bot.privati[-1]
    print("OK giri di riprova 2/5/10/15 min")

    # 3) post vecchio oltre le 48 ore: avviso di toglierlo a mano
    lid = prepara()
    bot = BotFinto(cancella_ok=False)
    await C._job_repost(Ctx(bot, lid))
    assert len(bot.foto) == 1
    assert "toglilo a mano" in bot.privati[-1][1], bot.privati
    print("OK avviso post rimasto")

    # 4) wrapper dei lavori programmati (sondaggio, classifica, backup)
    chiamate = []

    async def lavoro(context):
        chiamate.append(1)
        if len(chiamate) <= 4:
            raise ERR

    avvolto = R.job_con_riprova(lavoro, "Sondaggio del lunedì", [ADMIN])
    bot = BotFinto()
    ctx = Ctx(bot, None)
    for tent in range(5):
        ctx.job = Job(tent if tent else None)
        ctx.job_queue = JobQueue()
        await avvolto(ctx)
        if tent < 4:
            assert ctx.job_queue.lavori and ctx.job_queue.lavori[0][2] == tent + 1
    assert len(chiamate) == 5 and not bot.privati
    # fallisce sempre: dopo l'ultimo giro avvisa gli admin
    async def sempre_giu(context):
        raise ERR
    avvolto = R.job_con_riprova(sempre_giu, "Backup giornaliero", [ADMIN])
    ctx.job, ctx.job_queue = Job(len(R.ATTESE_JOB)), JobQueue()
    await avvolto(ctx)
    assert not ctx.job_queue.lavori and "Backup giornaliero" in bot.privati[-1][1]
    # un TimedOut non si riprova (il messaggio potrebbe essere già uscito)
    assert not R.errore_di_connessione(TimedOut()) and R.errore_di_connessione(ERR)
    print("OK lavori programmati")


asyncio.run(scenario())
print("Tutto ok")
