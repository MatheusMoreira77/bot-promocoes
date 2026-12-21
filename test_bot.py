"""Testes com um Telegram falso (não usa internet nem o seu bot)."""
import os
import tempfile
import unittest
from datetime import datetime

import bot


class FalsoTelegram:
    def __init__(self, updates=None):
        self.updates = updates or []
        self.enviadas = []  # (chat_id, texto)

    def chamar(self, metodo, **p):
        if metodo == "getUpdates":
            off = p.get("offset", 0)
            return [u for u in self.updates if u["update_id"] >= off]
        if metodo == "sendMessage":
            self.enviadas.append((p["chat_id"], p["text"]))
            return {}
        raise AssertionError(metodo)


def msg(uid, texto, de=111, tipo="private"):
    return {"update_id": uid, "message": {"text": texto, "from": {"id": de}, "chat": {"type": tipo, "id": de}}}


class Testes(unittest.TestCase):
    def setUp(self):
        self.dir = tempfile.TemporaryDirectory()
        self.db = bot.abrir_db(os.path.join(self.dir.name, "t.db"))

    def tearDown(self):
        self.db.close()
        self.dir.cleanup()

    def test_interpretar(self):
        d, e = bot.interpretar("https://s.shopee.com.br/abc | SSD 1TB | R$ 289 | OFF10")
        self.assertIsNone(e)
        self.assertEqual(d[1:], ("SSD 1TB", "R$ 289", "OFF10"))
        self.assertIsNone(bot.interpretar("https://amzn.to/x | Mouse")[1])
        self.assertIsNotNone(bot.interpretar("https://site-estranho.com/x | Coisa")[1])
        self.assertIsNotNone(bot.interpretar("http://shope.ee/x | Sem https")[1])
        self.assertIsNotNone(bot.interpretar("https://evil-shope.ee/x | Falso")[1])
        self.assertIsNotNone(bot.interpretar("https://shope.ee/x")[1])

    def test_formatar_escapa_html(self):
        t = bot.formatar("<b>x</b> & y", "R$ 1", "", "https://shope.ee/a?b=1&c=2")
        self.assertNotIn("<b>x</b> &", t)
        self.assertIn("&amp;", t)

    def test_enfileira_so_do_dono_e_no_privado(self):
        tg = FalsoTelegram([
            msg(1, "https://shope.ee/a | Fone\nhttps://shope.ee/b | Mouse | R$ 50"),
            msg(2, "https://shope.ee/c | Intruso", de=999),               # outra pessoa
            msg(3, "https://shope.ee/d | No grupo", tipo="supergroup"),    # não é privado
            msg(4, "https://shope.ee/a | Fone"),                           # repetida
        ])
        bot.processar_mensagens(tg, self.db, 111)
        n = self.db.execute("SELECT COUNT(*) FROM ofertas").fetchone()[0]
        self.assertEqual(n, 2)
        self.assertIn("já estava", tg.enviadas[-1][1])
        # offset salvo: rodar de novo não reprocessa nada
        antes = len(tg.enviadas)
        bot.processar_mensagens(tg, self.db, 111)
        self.assertEqual(len(tg.enviadas), antes)

    def test_posta_com_limite_e_horario(self):
        tg = FalsoTelegram([msg(1, "\n".join(f"https://shope.ee/{i} | Item {i}" for i in range(5)))])
        bot.processar_mensagens(tg, self.db, 111)
        tg.enviadas.clear()
        # de madrugada: não posta
        madrugada = datetime(2026, 12, 21, 3, 0, tzinfo=bot.FUSO)
        self.assertEqual(bot.postar(tg, self.db, -100, 2, 8, 23, madrugada, pausa=0), 0)
        # de dia: posta 2 por rodada, em ordem
        dia = datetime(2026, 12, 21, 12, 0, tzinfo=bot.FUSO)
        self.assertEqual(bot.postar(tg, self.db, -100, 2, 8, 23, dia, pausa=0), 2)
        self.assertEqual(bot.postar(tg, self.db, -100, 2, 8, 23, dia, pausa=0), 2)
        self.assertEqual(bot.postar(tg, self.db, -100, 2, 8, 23, dia, pausa=0), 1)
        self.assertEqual(bot.postar(tg, self.db, -100, 2, 8, 23, dia, pausa=0), 0)
        self.assertEqual(len(tg.enviadas), 5)
        self.assertIn("Item 0", tg.enviadas[0][1])
        self.assertTrue(all(c == -100 for c, _ in tg.enviadas))


if __name__ == "__main__":
    unittest.main()
