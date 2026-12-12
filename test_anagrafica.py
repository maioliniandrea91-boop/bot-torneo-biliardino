"""Prova della sotto-scheda «Giocatori» (anagrafica) del pannello Tornei via HTTP:
python3 test_anagrafica.py  (database temporaneo, Telegram finto)"""
import asyncio
import json

import test_pannello as T   # imposta BOT_TOKEN/ADMIN_IDS/DB_PATH temporanei
from aiohttp.test_utils import TestClient, TestServer

import app_tornei as A
import logica_tornei as L
import statistiche as S
from config import CHIAVE_CHAT_GIOCO_LIBERO, is_admin
from database import db_connect, scrivi_stato

ADMIN, UTENTE, GRUPPO = T.ADMIN, T.UTENTE, T.GRUPPO


async def main():
    A.registra(type("X", (), {"add_handler": lambda *a: None})(), db_connect,
               is_admin, None, None, T.TOKEN, {ADMIN})
    c = db_connect()
    S.crea_tabelle(c)
    A.crea_tabelle(c)
    scrivi_stato(c, CHIAVE_CHAT_GIOCO_LIBERO, str(GRUPPO))
    # torneo 1 (archiviato): «Giani» refuso di Gianni, con podio e stato dell'app
    assert L.iscrivi_coppia(c, ADMIN, "a", "Giani-Luca", admin=True).ok
    t1 = c.execute("SELECT id FROM tornei WHERE chiuso = 0").fetchone()[0]
    S.registra_coppia(c, "Giani-Luca")
    c.execute("UPDATE tornei SET podio_primo = 'Giani-Luca' WHERE id = ?", (t1,))
    c.execute("INSERT INTO app_tornei (torneo_id, stato) VALUES (?, ?)",
              (t1, json.dumps({"fase": "finito", "coppie": ["Giani-Luca"], "punti": {"Giani-Luca": 3}})))
    assert L.apri_nuovo_torneo(c, "Torneo 2").ok
    S.trova_o_crea(c, "Gino")
    S.trova_o_crea(c, "Refuso")
    c.commit()
    ids = dict((n, i) for i, n in c.execute("SELECT id, nome FROM giocatori"))

    bot = T.BotFinto()
    cli = TestClient(TestServer(A.crea_web_app(bot)))
    await cli.start_server()

    async def az(uid=ADMIN, **d):
        r = await cli.post("/api/pannello/giocatori", json=d, headers={"X-Init-Data": T.init_data(uid)})
        return r.status, await r.json()

    async def elenco():
        r = await cli.get("/api/pannello/giocatori", headers={"X-Init-Data": T.init_data(ADMIN)})
        assert r.status == 200
        return await r.json()

    # ---- sicurezza
    assert (await cli.get("/api/pannello/giocatori")).status == 401
    assert (await cli.get("/api/pannello/giocatori", headers={"X-Init-Data": T.init_data(UTENTE)})).status == 403
    assert (await az(UTENTE, azione="elimina", id=ids["Refuso"]))[0] == 403

    # torneo attivo dal pannello (lista nel gruppo) + una sfida di Giani
    r = await cli.post("/api/pannello", json={"azione": "iscrivi", "g1": "Gianni", "g2": "Paolo"},
                       headers={"X-Init-Data": T.init_data(ADMIN)})
    assert (await r.json())["ok"]
    c = db_connect()
    ids = dict((n, i) for i, n in c.execute("SELECT id, nome FROM giocatori"))
    numeri, _ = S.salva_sfide(c, [(["Giani", "Luca"], ["Paolo", "Gino"], 5, 2)], S._oggi(), ADMIN)
    c.commit()

    # ---- elenco e doppioni
    d = await elenco()
    g = {x["nome"]: x for x in d["giocatori"]}
    assert g["Giani"]["sfide"] == 1 and g["Giani"]["tornei"] == 1 and g["Gianni"]["tornei"] == 1, g
    coppie = [(x["doppione"]["nome"], x["giusto"]["nome"]) for x in d["doppioni"]]
    assert ("Gianni", "Giani") in coppie or ("Giani", "Gianni") in coppie, coppie
    assert not any("Luca" in p for p in coppie)   # hanno giocato insieme: mai proposti

    # ---- scheda
    _, r = await az(azione="scheda", id=ids["Giani"])
    assert r["ok"] and r["scheda"]["sfide"] == {"n": 1, "v": 1, "p": 0, "pari": 0}
    assert r["scheda"]["medaglie"] == [1, 0, 0] and r["scheda"]["elo"]["g"] == 7, r

    # ---- anteprima e unione Giani -> Gianni
    _, r = await az(azione="esamina_unione", doppione=ids["Giani"], giusto=ids["Gianni"])
    e = r["esame"]
    assert r["ok"] and e["sfide"] == 1 and e["coppie"] == 1 and e["podi"] == 1 and not e["conflitti"], e
    assert "Giani-Luca → Gianni-Luca" in e["esempi"]
    _, r = await az(azione="unisci", doppione=ids["Giani"], giusto=ids["Gianni"])
    assert r["ok"] and "unito" in r["testo"], r
    c = db_connect()
    assert c.execute("SELECT nome_squadra FROM squadre WHERE torneo_id = ?", (t1,)).fetchone()[0] == "Gianni-Luca"
    assert c.execute("SELECT podio_primo FROM tornei WHERE id = ?", (t1,)).fetchone()[0] == "Gianni-Luca"
    st = json.loads(c.execute("SELECT stato FROM app_tornei WHERE torneo_id = ?", (t1,)).fetchone()[0])
    assert st["coppie"] == ["Gianni-Luca"] and st["punti"] == {"Gianni-Luca": 3}, st
    assert c.execute("SELECT a1 FROM sfide WHERE id = ?", (numeri[0],)).fetchone()[0] == ids["Gianni"]
    assert S.cerca_giocatore(c, "giani")[1] == "Gianni"
    assert dict((n, m) for n, m in S.calcola_medagliere(c, None)[0])["Gianni"] == [1, 0, 0]
    assert not any("Giani" in (x["doppione"]["nome"], x["giusto"]["nome"]) for x in (await elenco())["doppioni"])

    # ---- conflitto: stessi due nella stessa sfida -> unione bloccata
    _, r = await az(azione="esamina_unione", doppione=ids["Paolo"], giusto=ids["Gino"])
    assert r["ok"] and r["esame"]["conflitti"], r
    _, r = await az(azione="unisci", doppione=ids["Paolo"], giusto=ids["Gino"])
    assert not r["ok"] and "sfida" in r["errore"], r

    # ---- rinomina: torneo attivo e lista nel gruppo corretti in silenzio
    modifiche = len(bot.modificati)
    _, r = await az(azione="rinomina", id=ids["Paolo"], nome="paolo r.")
    assert r["ok"] and "Paolo R" in r["testo"], r
    c = db_connect()
    tid = c.execute("SELECT id FROM tornei WHERE chiuso = 0").fetchone()[0]
    assert [n for _, n in L.squadre_torneo(c, tid)] == ["Gianni-Paolo R"]
    assert len(bot.modificati) > modifiche and "Gianni-Paolo R" in bot.modificati[-1][2]
    assert S.cerca_giocatore(c, "paolo")[1] == "Paolo R"   # il vecchio resta soprannome
    _, r = await az(azione="rinomina", id=ids["Gino"], nome="Gianni")
    assert not r["ok"] and r["unisci_con"]["nome"] == "Gianni", r
    _, r = await az(azione="rinomina", id=ids["Gino"], nome="Gi-no")
    assert not r["ok"]

    # ---- app tornei in gironi: il torneo attivo non si tocca
    c.execute("INSERT INTO app_tornei (torneo_id, stato) VALUES (?, ?)", (tid, json.dumps({"fase": "gironi"})))
    c.commit()
    _, r = await az(azione="rinomina", id=ids["Gianni"], nome="Giovanni")
    assert not r["ok"] and "in corso" in r["errore"], r
    _, r = await az(azione="rinomina", id=ids["Luca"], nome="Luca B.")   # non è nel torneo attivo: si può
    assert r["ok"], r
    c.execute("DELETE FROM app_tornei WHERE torneo_id = ?", (tid,))
    c.commit()

    # ---- soprannomi
    _, r = await az(azione="soprannome_piu", id=ids["Gino"], soprannome="ginetto")
    assert r["ok"] and S.cerca_giocatore(db_connect(), "Ginetto")[1] == "Gino"
    _, r = await az(azione="soprannome_piu", id=ids["Gino"], soprannome="Refuso")
    assert not r["ok"] and r["unisci_con"]["nome"] == "Refuso"
    _, r = await az(azione="soprannome_meno", id=ids["Gino"], soprannome="gino")
    assert not r["ok"]   # nome principale
    _, r = await az(azione="soprannome_meno", id=ids["Gino"], soprannome="ginetto")
    assert r["ok"] and S.cerca_giocatore(db_connect(), "ginetto") is None

    # ---- elimina: solo senza sfide né tornei
    _, r = await az(azione="elimina", id=ids["Gino"])
    assert not r["ok"] and "sfide" in r["errore"]
    _, r = await az(azione="elimina", id=ids["Refuso"])
    assert r["ok"] and S.cerca_giocatore(db_connect(), "refuso") is None

    # ---- «sono diversi»: non più proposti
    c = db_connect()
    S.trova_o_crea(c, "Marco")
    S.trova_o_crea(c, "Marco R")
    c.commit()
    ids = dict((n, i) for i, n in c.execute("SELECT id, nome FROM giocatori"))
    assert any({x["doppione"]["nome"], x["giusto"]["nome"]} == {"Marco", "Marco R"} for x in (await elenco())["doppioni"])
    _, r = await az(azione="non_doppioni", a=ids["Marco"], b=ids["Marco R"])
    assert r["ok"]
    assert not any({x["doppione"]["nome"], x["giusto"]["nome"]} == {"Marco", "Marco R"} for x in (await elenco())["doppioni"])

    # ---- nome nuovo simile a uno esistente: avviso agli admin («forse è…?»)
    n0 = len(bot.inviati)
    r = await cli.post("/api/iscrizione", json={"azione": "iscrivi", "g1": "Marcco", "g2": "Zeta"},
                       headers={"X-Init-Data": T.init_data(UTENTE)})
    assert (await r.json())["ok"]
    privati = [m for m in bot.inviati[n0:] if m[1] == ADMIN]
    assert len(privati) == 1 and "«Marcco» — forse è «Marco»" in privati[0][2] and "Zeta" not in privati[0][2], privati
    n0 = len(bot.inviati)
    r = await cli.post("/api/pannello", json={"azione": "iscrivi", "g1": "Lucaa", "g2": "Ypsilon"},
                       headers={"X-Init-Data": T.init_data(ADMIN)})
    r = await r.json()
    assert r["ok"] and "forse è" in r["avviso"] and "Luca B" in r["avviso"], r
    assert not [m for m in bot.inviati[n0:] if m[1] == ADMIN]   # l'admin lo vede a schermo, niente privato
    r = await cli.post("/api/iscrizione", json={"azione": "iscrivi", "g1": "Nuovissimo", "g2": "Altrettanto"},
                       headers={"X-Init-Data": T.init_data(UTENTE + 1)})
    assert (await r.json())["ok"]
    assert not [m for m in bot.inviati if m[1] == ADMIN and "Nuovissimo" in m[2]]   # nessun simile: nessun avviso

    await cli.close()
    print("test_anagrafica: tutto OK")


if __name__ == "__main__":
    asyncio.run(main())
