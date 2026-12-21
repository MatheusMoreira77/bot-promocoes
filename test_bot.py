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
        if metodo == "sendPhoto":
            self.enviadas.append((p["chat_id"], "[foto " + p["photo"] + "] " + p["caption"]))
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
        self.assertEqual(bot.postar(tg, self.db, -100, 2, range(8, 23), madrugada, pausa=0), 0)
        # de dia: posta 2 por rodada, em ordem
        dia = datetime(2026, 12, 21, 12, 0, tzinfo=bot.FUSO)
        self.assertEqual(bot.postar(tg, self.db, -100, 2, range(8, 23), dia, pausa=0), 2)
        self.assertEqual(bot.postar(tg, self.db, -100, 2, range(8, 23), dia, pausa=0), 2)
        self.assertEqual(bot.postar(tg, self.db, -100, 2, range(8, 23), dia, pausa=0), 1)
        self.assertEqual(bot.postar(tg, self.db, -100, 2, range(8, 23), dia, pausa=0), 0)
        self.assertEqual(len(tg.enviadas), 5)
        self.assertIn("Item 0", tg.enviadas[0][1])
        self.assertTrue(all(c == -100 for c, _ in tg.enviadas))


    def test_post_novo_visual(self):
        # o caso do Monitor TUF: mandou "link | título | marca | preço" sem o /add
        d, _ = bot.interpretar("https://meli.la/1nf47Je | Monitor TUF 24' | Asus | 1057,67")
        t = bot.formatar(*d[1:], d[0])
        self.assertIn("💵 <b>R$ 1.057,67</b>", t)
        self.assertNotIn("Cupom", t)
        t = bot.formatar("Elixir", "de R$ 289,90 por R$ 249,90 com cupom (-14%)", "K20", "https://meli.la/k")
        self.assertIn("<s>R$ 289,90</s> por <b>R$ 249,90</b> (-14%)", t)
        self.assertIn("<code>K20</code>", t)

    def test_intervalo_entre_posts(self):
        tg = FalsoTelegram([msg(1, "\n".join(f"https://shope.ee/{i} | Item {i}" for i in range(3)))])
        bot.processar_mensagens(tg, self.db, 111)
        t0 = datetime(2026, 12, 21, 12, 7, tzinfo=bot.FUSO)
        rodada = lambda m: bot.postar(tg, self.db, -100, 1, range(8, 23), t0 + bot.timedelta(minutes=m),
                                      pausa=0, intervalo=25)
        self.assertEqual([rodada(0), rodada(15), rodada(30), rodada(45), rodada(60)], [1, 0, 1, 0, 1])

    def test_so_nos_horarios_escolhidos(self):
        tg = FalsoTelegram([msg(1, "\n".join(f"https://shope.ee/{i} | Item {i}" for i in range(9)))])
        bot.processar_mensagens(tg, self.db, 111)
        horas = {9, 12, 15, 17}
        postados = sum(bot.postar(tg, self.db, -100, 1, horas, datetime(2026, 12, 21, h, m, tzinfo=bot.FUSO),
                                  pausa=0, intervalo=10)
                       for h in range(8, 19) for m in (7, 22, 37, 52))
        self.assertEqual(postados, 9)  # 4 às 9h, 4 às 12h, 1 às 15h (acabou a fila)
        self.assertTrue(all(c == -100 for c, _ in tg.enviadas[1:]))

    def test_valor(self):
        self.assertEqual(bot.valor("R$ 1.299,90"), 1299.9)
        self.assertEqual(bot.valor("269,90"), 269.9)
        self.assertEqual(bot.valor("R$229"), 229)
        self.assertEqual(bot.valor("99.90"), 99.9)
        self.assertIsNone(bot.valor("abc"))
        self.assertEqual(bot.reais(1299.9), "R$ 1.299,90")

    def test_catalogo_e_cupons_do_dia(self):
        cupons = ("🎟️ KERASTASE20 👉 R$20 OFF\nCompra mín.: R$229\n🔗 https://bit.ly/4lT0pET\n\n"
                  "🎟️ REDKENMELI 👉 R$15 OFF\nCompra mín.: R$119\n🔗 https://bit.ly/4jLtTU4\n\n"
                  "🎟️ MATRIXMELI 👉 R$20 OFF\nCompra mín.: R$99\n🔗 https://bit.ly/4jOZiU9")
        foto = {"update_id": 2, "message": {
            "caption": "/add https://meli.la/k1 | Kérastase Elixir 100ml | Kérastase | 269,90 | 289,90",
            "photo": [{"file_id": "pequena"}, {"file_id": "grande"}],
            "from": {"id": 111}, "chat": {"type": "private", "id": 111}}}
        tg = FalsoTelegram([
            msg(1, "/add https://meli.la/r1 | Redken Shampoo | Redken | 100,00"),  # abaixo do mínimo
            foto,
            msg(3, cupons),
        ])
        bot.processar_mensagens(tg, self.db, 111)
        resumo = tg.enviadas[-1][1]
        self.assertIn("✅ KERASTASE20 → 1", resumo)
        self.assertIn("⚠️ REDKENMELI", resumo)
        self.assertIn("⚠️ MATRIXMELI", resumo)
        oferta = self.db.execute("SELECT link,preco,cupom,foto FROM ofertas").fetchall()
        self.assertEqual(oferta, [("https://meli.la/k1",
                                   "de R$ 289,90 por R$ 249,90 com cupom (-14%)", "KERASTASE20", "grande")])
        # posta com foto e com o link do dono (nunca o bit.ly da mensagem)
        tg.enviadas.clear()
        dia = datetime.now(bot.FUSO).replace(hour=12)
        self.assertEqual(bot.postar(tg, self.db, -100, 2, range(8, 23), dia, pausa=0), 1)
        self.assertIn("[foto grande]", tg.enviadas[0][1])
        self.assertIn("meli.la/k1", tg.enviadas[0][1])
        self.assertNotIn("bit.ly", tg.enviadas[0][1])
        # mesmo cupom no dia seguinte: não repete (postado há menos de 3 dias)
        self.assertIn("⏸️ 1", bot.aplicar_cupons(self.db, cupons, dia + bot.timedelta(days=1)))
        # depois de 3 dias volta para a fila
        self.assertIn("✅ KERASTASE20", bot.aplicar_cupons(self.db, cupons, dia + bot.timedelta(days=4)))

    def test_cupom_de_ontem_nao_posta(self):
        self.db.execute("INSERT INTO catalogo VALUES('https://meli.la/m','Matrix Óleo','Matrix',150,NULL,NULL)")
        ontem = datetime(2026, 12, 20, 12, 0, tzinfo=bot.FUSO)
        bot.aplicar_cupons(self.db, "MATRIXMELI 👉 10% OFF", ontem)
        tg = FalsoTelegram()
        hoje = datetime(2026, 12, 21, 12, 0, tzinfo=bot.FUSO)
        self.assertEqual(bot.postar(tg, self.db, -100, 2, range(8, 23), hoje, pausa=0), 0)
        self.assertEqual(bot.postar(tg, self.db, -100, 2, range(8, 23), ontem, pausa=0), 1)
        self.assertIn("R$ 135,00", tg.enviadas[0][1])


if __name__ == "__main__":
    unittest.main()
