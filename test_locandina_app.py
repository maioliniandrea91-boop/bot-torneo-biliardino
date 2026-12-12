"""Prova della sotto-scheda «Locandina» del pannello admin (Mini App) via HTTP,
con un Telegram finto: python3 test_locandina_app.py  (database temporaneo)"""
import asyncio
import os
import tempfile
from datetime import datetime, timedelta

CARTELLA = tempfile.mkdtemp()
os.environ["BOT_TOKEN"] = "123:prova"
os.environ["ADMIN_IDS"] = "1"
os.environ["DB_PATH"] = os.path.join(CARTELLA, "locandina.db")
from aiohttp.test_utils import TestClient, TestServer  # noqa: E402

import app_tornei as A  # noqa: E402
import comando_locandina as C  # noqa: E402
import locandina_app  # noqa: E402
import statistiche  # noqa: E402
from config import CHIAVE_CHAT_GIOCO_LIBERO, is_admin  # noqa: E402
from database import db_connect, scrivi_stato  # noqa: E402
from test_pannello import ADMIN, GRUPPO, TOKEN, UTENTE, BotFinto, init_data  # noqa: E402


class BotLoc(BotFinto):
    def __init__(self):
        super().__init__()
        self.didascalie, self.tastiere_tolte = [], []

    async def edit_message_caption(self, chat_id, message_id, caption, **k):
        self.didascalie.append((chat_id, message_id, caption))

    async def edit_message_reply_markup(self, chat_id, message_id, reply_markup=None):
        self.tastiere_tolte.append((chat_id, message_id))

    async def get_file(self, file_id):
        class F:
            async def download_as_bytearray(self):
                return bytearray(b"\xff\xd8\xff" + b"j" * 50)
        return F()


class JobFinto:
    def __init__(self):
        self.lavori = {}

    def run_once(self, f, when, data=None, name=None):
        self.lavori[name] = when

    def get_jobs_by_name(self, name):
        if name not in self.lavori:
            return []
        lavori = self.lavori
        return [type("J", (), {"schedule_removal": lambda s: lavori.pop(name, None)})()]


async def main():
    A.registra(type("X", (), {"add_handler": lambda *a: None})(), db_connect,
               is_admin, None, None, TOKEN, {ADMIN})
    conn = db_connect()
    statistiche.crea_tabelle(conn)
    scrivi_stato(conn, CHIAVE_CHAT_GIOCO_LIBERO, str(GRUPPO))
    conn.commit()
    bot, jq = BotLoc(), JobFinto()
    cli = TestClient(TestServer(A.crea_web_app(bot, jq)))
    await cli.start_server()
    H = {"X-Init-Data": init_data(ADMIN)}

    async def az(uid=ADMIN, **d):
        r = await cli.post("/api/pannello/locandina", json=d, headers={"X-Init-Data": init_data(uid)})
        return r.status, await r.json()

    async def stato():
        r = await cli.get("/api/pannello/locandina", headers=H)
        assert r.status == 200
        return await r.json()

    # ---- sicurezza: solo admin
    assert (await cli.get("/api/pannello/locandina")).status == 401
    assert (await cli.get("/api/pannello/locandina", headers={"X-Init-Data": init_data(UTENTE)})).status == 403
    assert (await az(UTENTE, azione="anteprima"))[0] == 403

    s = await stato()
    p = s["predefiniti"]
    assert p["ora"] == "21:30" and p["quota"] == "20€" and p["premi"] == "BV" and p["max"] == 18
    assert datetime.fromisoformat(p["data"]).weekday() == 4   # venerdì
    assert s["bozza"] is None and s["ultima"] is None and s["gruppo"]

    data = (datetime.now(C.FUSO) + timedelta(days=10)).date()
    modulo = {"data": data.isoformat(), "formule": ["volo", "tradizionale"], "cinque_x": True,
              "ora": "22:00", "quota": "25", "premi": "coppe e medaglie", "max": 14,
              "extra": "Porta il tuo compagno!", "nuovo_torneo": True, "ripeti": True}

    # ---- controlli del modulo (stessi di /locandina)
    _, r = await az(azione="anteprima", **{**modulo, "formule": []})
    assert not r["ok"] and "formula" in r["errore"]
    _, r = await az(azione="anteprima", **{**modulo, "data": "2020-01-01"})
    assert not r["ok"] and "passata" in r["errore"]
    _, r = await az(azione="anteprima", **{**modulo, "max": 99})
    assert not r["ok"] and "Massimo" in r["errore"]
    _, r = await az(azione="anteprima", **{**modulo, "ora": "25:00"})
    assert not r["ok"]
    _, r = await az(azione="anteprima", **{**modulo, "extra": "x" * 1100})
    assert not r["ok"] and "lungo" in r["errore"]
    assert not bot.inviati   # niente in chat finché i dati non sono validi

    # ---- anteprima: immagine nel pannello + copia in privato con i bottoni
    _, r = await az(azione="anteprima", **modulo)
    assert r["ok"] and r["img"].startswith("data:image/png;base64,"), r
    b = r["bozza"]
    assert "Porta il tuo compagno!" in b["caption"] and "Massimo coppie: 14." in b["caption"]
    assert "22:00" in b["caption"] and b["nuovo_torneo"] and b["ripeti"]
    assert bot.inviati[-1][:2] == ("foto", ADMIN)
    nome = db_connect().execute("SELECT nome_torneo FROM locandine WHERE id = ?", (b["id"],)).fetchone()[0]
    assert nome == f"{data.day:02d}/{data.month:02d} 5X Volo-Tradizionale", nome
    img = await cli.get(f"/api/pannello/locandina/img?id={b['id']}", headers=H)
    assert img.status == 200 and (await img.read())[:4] == b"\x89PNG"
    assert (await stato())["bozza"]["id"] == b["id"]   # riaprendo la Mini App la ritrovi

    # anteprima rifatta: la vecchia bozza viene annullata (bottoni tolti in privato)
    _, r = await az(azione="anteprima", **{**modulo, "formule": ["rollerball"], "cinque_x": False},
                    sostituisce=b["id"])
    vecchia, b = b, r["bozza"]
    assert r["ok"] and b["id"] != vecchia["id"]
    stato_v = db_connect().execute("SELECT stato FROM locandine WHERE id = ?", (vecchia["id"],)).fetchone()[0]
    assert stato_v == "annullata" and bot.tastiere_tolte

    # ---- testo e interruttori sulla bozza (copia in privato aggiornata)
    _, r = await az(azione="testo", id=b["id"], testo="Si parte alle 22 in punto")
    assert r["ok"] and "Si parte alle 22" in r["bozza"]["caption"] and bot.didascalie
    _, r = await az(azione="ripeti", id=b["id"], valore=False)
    assert r["ok"] and not r["bozza"]["ripeti"] and "Ripubblicazione: no." in r["bozza"]["caption"]
    _, r = await az(azione="nuovo_torneo", id=b["id"], valore=False)
    assert r["ok"] and "nessun cambio" in r["bozza"]["caption"]
    await az(azione="nuovo_torneo", id=b["id"], valore=True)

    # ---- programma (orario passato rifiutato), poi annulla dall'elenco
    passato = (datetime.now(C.FUSO) - timedelta(hours=1)).strftime("%Y-%m-%dT%H:%M")
    _, r = await az(azione="programma", id=b["id"], quando=passato)
    assert not r["ok"] and "passato" in r["errore"]
    futuro = (datetime.now(C.FUSO) + timedelta(days=1)).strftime("%Y-%m-%dT%H:%M")
    _, r = await az(azione="programma", id=b["id"], quando=futuro)
    assert r["ok"] and "programmata" in r["testo"] and f"locandina_{b['id']}" in jq.lavori
    s = await stato()
    assert [x["id"] for x in s["programmate"]] == [b["id"]] and s["bozza"] is None
    _, r = await az(azione="annulla", id=b["id"])
    assert r["ok"] and f"locandina_{b['id']}" not in jq.lavori
    assert (await stato())["programmate"] == []

    # ---- nuova anteprima e pubblicazione: apre il torneo, massimo applicato
    _, r = await az(azione="anteprima", **modulo)
    b = r["bozza"]
    _, r = await az(azione="pubblica", id=b["id"])
    assert r["ok"] and "pubblicata nel gruppo" in r["testo"] and "aperto" in r["testo"], r
    assert bot.inviati[-1][:2] == ("foto", GRUPPO) and "Porta il tuo compagno!" in bot.inviati[-1][2]
    att = db_connect().execute("SELECT nome, max_coppie FROM tornei WHERE chiuso = 0").fetchone()
    assert att == (f"{data.day:02d}/{data.month:02d} 5X Volo-Tradizionale", 14), att
    _, r = await az(azione="pubblica", id=b["id"])
    assert not r["ok"] and "già pubblicata" in r["errore"]
    _, r = await az(azione="testo", id=b["id"], testo="x")   # pubblicata: va col percorso /didascalia
    assert r["ok"] and bot.didascalie[-1][0] == GRUPPO and bot.didascalie[-1][2].startswith("🏆")
    s = await stato()
    u = s["ultima"]
    assert u["id"] == b["id"] and u["del_torneo_attivo"] and u["ripeti"] and u["prossimo"]

    # ---- ripubblica e ferma il giro
    _, r = await az(azione="ripubblica", id=b["id"])
    assert r["ok"] and "ripubblicata" in r["testo"], r
    _, r = await az(azione="ferma", id=b["id"])
    assert r["ok"] and "fermate" in r["testo"]
    assert not (await stato())["ultima"]["ripeti"]
    _, r = await az(azione="ferma", id=b["id"])
    assert not r["ok"]
    _, r = await az(azione="pubblica", id=9999)
    assert not r["ok"] and "non trovata" in r["errore"]

    # ---- vedi / scarica / modifica della locandina pubblicata (torneo che resta lo stesso)
    _, r = await az(azione="modulo", id=b["id"])
    m = r["modulo"]
    assert r["ok"] and m["data"] == data.isoformat() and m["formule"] == ["volo", "tradizionale"] and m["cinque_x"]
    assert m["quota"] == "25€" and m["max"] == 14 and not m["parziale"], m
    _, r = await az(azione="file", id=b["id"])
    assert r["ok"] and bot.inviati[-1][:2] == ("doc", ADMIN) and bot.inviati[-1][2].endswith(".png")
    conn = db_connect()
    tornei_prima = conn.execute("SELECT COUNT(*) FROM tornei").fetchone()[0]
    tid_att = conn.execute("SELECT id FROM tornei WHERE chiuso = 0").fetchone()[0]
    msg_vecchio = conn.execute("SELECT msg_gruppo FROM locandine WHERE id = ?", (b["id"],)).fetchone()[0]
    data2 = data + timedelta(days=1)
    corr = {**modulo, "data": data2.isoformat(), "formule": ["volo"], "cinque_x": False, "max": 16,
            "nuovo_torneo": True, "corregge": b["id"]}
    _, r = await az(azione="anteprima", **corr)
    c = r["bozza"]
    assert r["ok"] and c["corregge"] == b["id"] and c["corregge_stato"] == "pubblicata" and not c["nuovo_torneo"]
    assert "Sostituisce la n°" in c["caption"] and "nuova data" in c["caption"], c["caption"]
    _, r = await az(azione="programma", id=c["id"], quando=futuro)
    assert not r["ok"] and "Sostituisci" in r["errore"]
    _, r = await az(azione="pubblica", id=c["id"])
    assert r["ok"] and "sostituita" in r["testo"] and "rinominato" in r["testo"], r
    post = [x for x in bot.inviati if x[0] == "foto" and x[1] == GRUPPO][-1][2]
    assert post.startswith("🔄 Locandina aggiornata: nuova data") and "formula Volo" in post and "massimo 16" in post, post
    assert (GRUPPO, msg_vecchio) in bot.cancellati
    conn = db_connect()
    assert conn.execute("SELECT stato FROM locandine WHERE id = ?", (b["id"],)).fetchone()[0] == "sostituita"
    assert conn.execute("SELECT COUNT(*) FROM tornei").fetchone()[0] == tornei_prima   # nessun torneo nuovo
    att = conn.execute("SELECT id, nome, max_coppie, data_torneo FROM tornei WHERE chiuso = 0").fetchone()
    assert att == (tid_att, f"{data2.day:02d}/{data2.month:02d} Volo", 16, data2.isoformat()), att
    assert (await stato())["ultima"]["id"] == c["id"]
    _, r = await az(azione="anteprima", **{**corr, "corregge": b["id"]})   # la vecchia non è più pubblicata
    assert not r["ok"] and "non è più" in r["errore"]

    # ---- modifica di una programmata: la nuova prende il posto della vecchia
    _, r = await az(azione="anteprima", **modulo)
    p1 = r["bozza"]["id"]
    await az(azione="programma", id=p1, quando=futuro)
    _, r = await az(azione="anteprima", **{**modulo, "ora": "21:00", "corregge": p1})
    p2 = r["bozza"]["id"]
    assert r["ok"] and "Prende il posto della n°" in r["bozza"]["caption"]
    _, r = await az(azione="programma", id=p2, quando=futuro)
    assert r["ok"] and f"locandina_{p1}" not in jq.lavori and f"locandina_{p2}" in jq.lavori
    assert [x["id"] for x in (await stato())["programmate"]] == [p2]
    await az(azione="annulla", id=p2)

    # ---- locandina caricata come foto (es. torneo al Laurus)
    import base64
    domenica = (datetime.now(C.FUSO).date() + timedelta(days=8)).isoformat()
    jpg = "data:image/jpeg;base64," + base64.b64encode(b"\xff\xd8\xff" + b"x" * 200).decode()
    car = {"caricata": True, "data": domenica, "ora": "16:00", "titolo": "Laurus", "max": 24,
           "testo": "🍺 Torneo al Birrificio Laurus", "nuovo_torneo": False, "ripeti": False, "extra": ""}
    _, r = await az(azione="anteprima", **car)
    assert not r["ok"] and "foto" in r["errore"], r
    _, r = await az(azione="anteprima", **{**car, "foto": jpg, "titolo": " "})
    assert not r["ok"] and "nome del torneo" in r["errore"]
    _, r = await az(azione="anteprima", **{**car, "foto": "data:image/heic;base64,AAAA"})
    assert not r["ok"] and "Formato" in r["errore"]
    _, r = await az(azione="anteprima", **{**car, "foto": jpg, "max": 99})
    assert not r["ok"] and "Massimo" in r["errore"]
    _, r = await az(azione="anteprima", **{**car, "foto": jpg})
    assert r["ok"] and r["img"].startswith("data:image/jpeg"), r
    k1 = r["bozza"]["id"]
    assert "🍺 Torneo al Birrificio Laurus" in r["bozza"]["caption"] and C.RIGA_ISCRIVI in r["bozza"]["caption"]
    _, r = await az(azione="anteprima", **{**car, "testo": "", "tieni_foto": k1, "sostituisce": k1})   # rifatta, stessa foto
    assert r["ok"] and r["img"] is None and "🏆 Laurus — " in r["bozza"]["caption"], r
    k2 = r["bozza"]["id"]
    assert bot.inviati[-1][0] == "foto"
    _, r = await az(azione="modulo", id=k2)
    assert r["modulo"]["caricata"] and r["modulo"]["titolo"] == "Laurus" and r["modulo"]["max"] == 24
    rimg = await cli.get(f"/api/pannello/locandina/img?id={k2}", headers=H)
    assert rimg.status == 200 and rimg.content_type == "image/jpeg"
    _, r = await az(azione="pubblica", id=k2)
    assert r["ok"], r
    _, r = await az(azione="file", id=k2)
    assert r["ok"] and bot.inviati[-1][2].endswith(".jpg"), bot.inviati[-1]
    _, r = await az(azione="anteprima", **{**car, "titolo": "Laurus Recanati", "tieni_foto": k2, "corregge": k2})
    assert r["ok"] and "torneo Laurus Recanati" in r["bozza"]["caption"] and "nuova immagine" not in r["bozza"]["caption"], r
    _, r = await az(azione="pubblica", id=r["bozza"]["id"])
    assert r["ok"] and "sostituita" in r["testo"], r
    assert C.dati_salvati(db_connect(), k2)["caricata"]

    # ---- caso Laurus: torneo chiuso a mano («Chiudi torneo»), poi locandina caricata con Nuovo torneo = SÌ
    import logica_tornei as L
    c2 = db_connect()
    assert L.chiudi_torneo_attivo(c2, forza=True).ok
    _, r = await az(azione="anteprima", **{**car, "foto": jpg, "nuovo_torneo": True})
    assert r["ok"] and "apro '" in r["bozza"]["caption"] and "Laurus" in r["bozza"]["caption"], r["bozza"]["caption"]
    _, r = await az(azione="pubblica", id=r["bozza"]["id"])
    assert r["ok"] and "Aperto '" in r["testo"] and "Laurus" in r["testo"], r
    att = db_connect().execute("SELECT nome, data_torneo, max_coppie, in_attesa FROM tornei WHERE chiuso = 0").fetchall()
    assert len(att) == 1 and att[0][0].endswith("Laurus") and att[0][1] == domenica and att[0][2] == 24 and not att[0][3], att

    # ---- locandina vecchia senza dati salvati: ricavati da nome, data e ora
    conn = db_connect()
    cur = conn.execute("INSERT INTO locandine (didascalia, stato, creato_il, nome_torneo, data_torneo, ora_torneo) "
                       "VALUES ('x', 'annullata', '2026-01-01', '05/12 5X Rollerball-Tradizionale', '2026-12-05', '22:00')")
    conn.commit()
    d_v = C.dati_salvati(conn, cur.lastrowid)
    assert d_v["formula"] == ["rollerball", "tradizionale"] and d_v["cinque_x"] and d_v["parziale"] and d_v["ora"] == "22:00"

    # ---- argomenti dal modulo = stessi di /locandina
    dati, err = locandina_app.argomenti_da_modulo({**modulo, "quota": "25,50 €", "max": None})
    assert err is None and dati["quota"] == "25.50€" and dati["max_coppie"] is None and dati["premi"] == "COPPE E MEDAGLIE"

    await cli.close()
    print("test_locandina_app: tutto OK")


if __name__ == "__main__":
    asyncio.run(main())
