"""Testes com um Telegram falso (não usa internet nem o seu bot)."""
import os
import re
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

    def test_canais_trocam_link_e_nao_repetem(self):
        def post(pid, quando, corpo):
            return (f'<div data-post="X/{pid}"><a class="tgme_widget_message_photo_wrap" '
                    f"style=\"background-image:url('https://cdn.telesco.pe/{pid}.jpg')\"></a>"
                    f'<div class="tgme_widget_message_text js-message_text">{corpo}</div>'
                    f'<time datetime="{quando}" class="time"></time></div>')
        pagina = "".join([
            post(10, "2026-12-21T14:00:00+00:00",  # 11h Brasília: mais de 3h, não pega
                 '🔥 Velho<br/>💵 R&#036; 10<br/><a href="https://amzn.to/velho">x</a>'),
            post(11, "2026-12-21T16:30:00+00:00",
                 '<i><b>🔥</b></i> Mouse G203<br/><br/>💵 R&#036;104,30<br/>🎟 Cupom: GAMER10<br/>'
                 '🔗 <a href="https://amzn.to/mouse">https://amzn.to/mouse</a>'),
            post(12, "2026-12-21T16:40:00+00:00",
                 '💵 Kit Meia<br/>💰 R&#036; 76<br/>com cupom:<br/>RESGATE O CUPOM<br/>'
                 '<a href="https://meli.la/meia">x</a>'),
            post(13, "2026-12-21T16:50:00+00:00",
                 'Lava Louças<br/>R&#036; 1655,08<br/><a href="https://s.shopee.com.br/x">x</a>'),
        ])
        web = {
            "https://amzn.to/mouse": ("https://www.amazon.com.br/dp/B087CT8PWY?tag=outro-20", ""),
            "https://meli.la/meia": ("https://www.mercadolivre.com.br/social/fulano?matt_word=fulano&ref=x",
                                     '<a href="https://produto.mercadolivre.com.br/MLB-123-kit-meia_JM">'
                                     '<a href="https://produto.mercadolivre.com.br/MLB-999-outra_JM">'),
        }
        original, bot.baixar = bot.baixar, lambda u: (pagina and ("", pagina)) if "t.me/s/" in u else web.get(u, (u, ""))
        self.addCleanup(setattr, bot, "baixar", original)
        agora = datetime(2026, 12, 21, 14, 0, tzinfo=bot.FUSO)  # 17h UTC

        self.assertEqual(bot.buscar_fontes(self.db, agora), 1)  # mesmo mouse nos 3 canais: entra 1 vez
        linha = self.db.execute("SELECT link,titulo,preco,cupom,foto FROM ofertas").fetchone()
        self.assertEqual(linha, ("https://www.amazon.com.br/dp/B087CT8PWY?tag=m77tech-20", "Mouse G203",
                                 "R$ 104,30", "GAMER10", "https://cdn.telesco.pe/11.jpg"))
        self.assertEqual(bot.buscar_fontes(self.db, agora), 0)  # rodada seguinte: nada repetido

        # com o ML ligado, a meia entra com o NOSSO código, e o falso cupom "RESGATE" não
        self.db.execute("DELETE FROM meta")
        self.addCleanup(setattr, bot, "ML_ATIVO", bot.ML_ATIVO)
        bot.ML_ATIVO = True
        bot.buscar_fontes(self.db, agora)
        meia = self.db.execute("SELECT link,cupom FROM ofertas WHERE titulo='Kit Meia'").fetchone()
        self.assertEqual(meia, ("https://produto.mercadolivre.com.br/MLB-123-kit-meia_JM?" + bot.ML_AFILIADO, ""))

    def test_suas_ofertas_antes_das_dos_canais(self):
        self.db.execute("INSERT INTO ofertas(link,titulo,fonte) VALUES('https://a.com/1','Canal velho','X')")
        self.db.execute("INSERT INTO ofertas(link,titulo,fonte) VALUES('https://a.com/2','Canal novo','X')")
        self.db.execute("INSERT INTO ofertas(link,titulo) VALUES('https://a.com/3','Minha 1')")
        self.db.execute("INSERT INTO ofertas(link,titulo) VALUES('https://a.com/4','Minha 2')")
        tg = FalsoTelegram()
        bot.postar(tg, self.db, -100, 4, range(24), datetime(2026, 12, 21, 12, tzinfo=bot.FUSO), pausa=0)
        ordem = [re.search(r"<b>(.*?)</b>", t)[1] for _, t in tg.enviadas]
        self.assertEqual(ordem, ["Minha 1", "Minha 2", "Canal novo", "Canal velho"])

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
