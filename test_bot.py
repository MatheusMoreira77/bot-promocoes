"""Testes com um Telegram falso (não usa internet nem o seu bot)."""
import hashlib
import io
import os
import re
import tempfile
import unittest
from datetime import datetime
from unittest import mock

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
        original, bot.foto_envio = bot.foto_envio, lambda f: f  # testes sem internet
        self.addCleanup(setattr, bot, "foto_envio", original)
        canais, bot.FONTES_AMAZON = bot.FONTES_AMAZON, ()  # cada teste usa só os canais dele
        self.addCleanup(setattr, bot, "FONTES_AMAZON", canais)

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

    def test_titulo_completo_ate_400_letras(self):
        agora = datetime(2026, 12, 22, 12, 0, tzinfo=bot.FUSO)
        originais = bot.ler_canal, bot.FONTES
        self.addCleanup(lambda: (setattr(bot, "ler_canal", originais[0]), setattr(bot, "FONTES", originais[1])))
        bot.FONTES = ("X",)
        longo = "Toshiba Smart TV " + "palavra " * 40 + "fim"  # 340 letras: sai inteiro
        bot.ler_canal = lambda c: [(1, agora, longo + "\nR$ 1899,99", ["https://www.amazon.com.br/dp/B0HCRDWF9C"], None)]
        bot.buscar_fontes(FalsoTelegram(), self.db, -100, agora)
        self.assertEqual(self.db.execute("SELECT titulo FROM ofertas").fetchone()[0], longo)
        self.assertEqual(bot.interpretar("https://amzn.to/x | " + longo)[0][1], longo)
        enorme = bot.interpretar("https://amzn.to/x | " + "palavra " * 90)[0][1]
        self.assertLessEqual(len(enorme), 400)
        self.assertTrue(enorme.endswith("palavra…"))  # acima de 400, para em palavra inteira

    def test_catalogo_mostra_o_que_voce_mandou(self):
        for i, (postado, expira, esgotado, fonte) in enumerate([
                ("2026-12-21T09:00:00-03:00", None, None, None), (None, None, None, None),
                (None, "2020-01-01", None, None), (None, None, "1", None), (None, None, None, "Canal")]):
            self.db.execute("INSERT INTO ofertas(link,titulo,preco,postado,expira,esgotado,fonte)"
                            " VALUES(?,?,'R$ 10,00',?,?,?,?)", (f"https://a.com/{i}", f"Item {i}", postado, expira, esgotado, fonte))
        tg = FalsoTelegram([msg(1, "/catalogo"), msg(2, "/fila")])
        bot.processar_mensagens(tg, self.db, 111)
        lista = tg.enviadas[0][1]
        for trecho in ("✅ postada | Item 0", "⏳ na fila | Item 1", "⌛ venceu | Item 2", "🚫 esgotada | Item 3"):
            self.assertIn(trecho, lista)
        self.assertNotIn("Item 4", lista)  # veio dos canais, não é sua
        self.assertIn("2 oferta(s)", tg.enviadas[1][1])  # Item 1 e Item 4; esgotada e vencida não contam

    def test_preco_de_por_e_aviso_de_esgotado(self):
        for texto, preco in (("De R$ 799 por R$ 496", "496"), ("de: R$ 1.299,90\n💰 Por: R$ 999,90", "999,90"),
                             ("💵 R$ 513 no PIX", "513"), ("Cabo de R$ 20 com frete", "20")):
            self.assertEqual(bot.PRECO_RE.search(texto)[1], preco)
        for texto in ("Esgota RÁPIDO 🙀 Cupom", "Vai esgotar!", "ACABOU DE CAIR"):
            self.assertIsNone(bot.ESGOTOU_RE.search(texto))
        for texto in ("Cupom MELI5L Esgotado!", "❌ ESGOTADA", "esgotou", "cupom X acabou"):
            self.assertIsNotNone(bot.ESGOTOU_RE.search(texto))

    def test_resposta_usa_o_preco_atual_da_origem(self):
        original = bot.ler_canal
        self.addCleanup(setattr, bot, "ler_canal", original)
        self.db.execute("INSERT INTO sugestoes(origem,msg_id) VALUES('X/7',50)")
        sugestao = {"message_id": 50, "caption": "💡 Micro-ondas\n💵 R$ 659,00"}
        bot.ler_canal = lambda c: [(6, None, "Outro R$ 1", [], None), (7, None, "Micro-ondas\nDe R$ 659 por R$ 420\nCupom: MELI5L 🎟️", [], None)]
        self.assertIn("R$ 420,00 | cupom MELI5L", bot.aceitar_sugestao(self.db, sugestao, "https://meli.la/a"))
        bot.ler_canal = lambda c: []  # canal fora do ar: fica o preço da mensagem
        self.assertIn("R$ 659,00", bot.aceitar_sugestao(self.db, sugestao, "https://meli.la/b"))

    def test_cupom_nos_formatos_dos_canais(self):
        for texto, cupom in (
                ("Use o Cupom: MELI5L 🎟️", "MELI5L"), ("Cupom: MELI5L 🎟️ + Selecione Pix", "MELI5L"),
                ("R$ 727 com cupom:\nMELI3E\n", "MELI3E"), ("cupom:\nPEGUEIJA ou MELISUPERCLUB", "PEGUEIJA"),
                ("R$ 159 com cupom: BUDS30 no app", "BUDS30"), ("🎟️ Cupom: GAMER10", "GAMER10"),
                ("Cupom: BDBR1\nRESGATE O CUPOM DE R$30 OFF", "BDBR1"),
                ("com cupom:\nRESGATE O CUPOM DE R$ 100 OFF", bot.RESGATE),
                ("🎟️ Resgate todos os cupons desta página:", bot.RESGATE), ("Resgate cupom no anuncio", bot.RESGATE),
                ("Cupom: 1091 moedas no APP", ""), ("Mouse R$ 50", "")):
            self.assertEqual(bot.ler_cupom(texto), cupom, texto)
        self.assertIn("🎟 Cupom: " + bot.RESGATE, bot.formatar("Mouse", "R$ 50", bot.RESGATE, "https://a.com"))
        for aviso in ("Cupom Shopee", "Novo Cupom Mercado Livre", "NOVOS CUPONS DE DESCONTO", "Cupons ML"):
            self.assertTrue(bot.AVISO_CUPOM_RE.match(aviso))

    def test_sugestao_com_preco_velho_ou_cupom_que_acabou(self):
        original = bot.ler_canal
        self.addCleanup(setattr, bot, "ler_canal", original)
        agora = datetime.now(bot.FUSO)
        hoje = agora.date().isoformat()
        post = {7: "Mochila\nDe R$ 216 por R$ 65", 8: "Perfume\nDe R$ 959 por R$ 500\nCupom: MELI5L 🎟️"}
        bot.ler_canal = lambda c: [(p, None, t, [], None) for p, t in post.items()]
        for pid, titulo, preco in ((7, "Mochila", "R$ 216,00"), (8, "Perfume", "R$ 959,00")):
            self.db.execute("INSERT INTO sugestoes(origem,titulo,preco,cupom,link,criado) VALUES(?,?,?,'','https://meli.la/x',?)",
                            (f"X/{pid}", titulo, preco, hoje))
        self.db.execute("INSERT INTO ofertas(link,titulo,cupom,esgotado,expira) VALUES('z','z','MELI5L','1',?)", (hoje,))
        tg = FalsoTelegram()
        self.assertEqual(bot.enviar_sugestoes(tg, self.db, 111, agora), 1)  # a do cupom que acabou não vai
        self.assertIn("R$ 65,00", tg.enviadas[0][1])
        self.db.execute("UPDATE sugestoes SET msg_id=80 WHERE origem='X/8'")  # sugestão que já estava no privado
        perfume = {"message_id": 80, "caption": "💡 Perfume\n💵 R$ 959,00"}
        self.assertIn("MELI5L acabou", bot.aceitar_sugestao(self.db, perfume, "https://meli.la/meu1"))
        self.assertEqual(self.db.execute("SELECT COUNT(*) FROM ofertas").fetchone()[0], 1)  # não entrou
        self.assertIn("R$ 540,00", bot.aceitar_sugestao(self.db, perfume, "https://meli.la/meu1 540"))
        # aviso de cupom que acabou derruba também a sugestão ainda guardada
        self.db.execute("INSERT INTO sugestoes(origem,cupom) VALUES('X/9','OFF20')")
        bot.marcar_esgotado(tg, self.db, -100, "Y/1", "Cupom OFF20 Esgotado!")
        self.assertEqual(self.db.execute("SELECT msg_id FROM sugestoes WHERE origem='X/9'").fetchone()[0], 0)

    def test_mensagem_de_cupons_vira_post(self):
        texto = ("Tem gente fazendo compras. E mais dois cupons! 🎁\n\n"
                 "🎟️ PRECOSPECIALML25 👉 25% OFF\nCompra mínima: R$1 | Desconto máx: R$500\n"
                 "Válido até 06.01, em produtos elegíveis.\n🔗 https://bit.ly/4tUK3xP\n\n"
                 "🎟️ OFERTAMELI30 👉 30% OFF\nCompra mínima: R$1 | Desconto máx: R$500\n"
                 "Válido até 07.01, em produtos elegíveis.\n🔗 https://bit.ly/4DgqYKK")
        tg = FalsoTelegram([msg(1, texto), msg(2, texto), msg(3, "/catalogo")])
        bot.processar_mensagens(tg, self.db, 111)
        self.assertEqual(tg.enviadas[0][1], "✅ Post com 2 cupom(ns) na fila do canal")  # sem avisos do /add
        self.assertIn("já mandou", tg.enviadas[1][1])
        self.assertIn("⏳ na fila | 🎟️ PRECOSPECIALML25", tg.enviadas[2][1])
        tg.enviadas.clear()
        self.assertEqual(bot.postar(tg, self.db, -100, 5, range(24), datetime.now(bot.FUSO), pausa=0), 1)
        self.assertEqual(tg.enviadas[0][1], (
            "🚨 <b>CUPONS MERCADO LIVRE</b>\n\n"
            "🎟️ <code>PRECOSPECIALML25</code> 👉 25% OFF\nCompra mínima: R$1 | Desconto máx: R$500\n"
            "Válido até 06.01, em produtos elegíveis.\n\n"
            "🎟️ <code>OFERTAMELI30</code> 👉 30% OFF\nCompra mínima: R$1 | Desconto máx: R$500\n"
            "Válido até 07.01, em produtos elegíveis."))
        self.assertEqual(bot.CUPOM_RE.search("ABC10 👉 10% OFF\nCompra mínima: R$99")[4], "99")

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

    def test_canais_amazon_sugestao_e_esgotado(self):
        def post(pid, quando, corpo):
            return (f'<div data-post="X/{pid}"><a class="tgme_widget_message_photo_wrap" '
                    f"style=\"background-image:url('https://cdn.telesco.pe/{pid}.jpg')\"></a>"
                    f'<div class="tgme_widget_message_text js-message_text">{corpo}</div>'
                    f'<time datetime="{quando}" class="time"></time></div>')
        posts = {
            10: post(10, "2026-12-21T14:00:00+00:00",  # 11h Brasília: mais de 3h, não pega
                     '🔥 Velho<br/>💵 R&#036; 10<br/><a href="https://amzn.to/velho">x</a>'),
            11: post(11, "2026-12-21T16:30:00+00:00",
                     '<i><b>🔥</b></i> Mouse G203<br/><br/>💵 R&#036;104,30<br/>🎟 Cupom: GAMER10<br/>'
                     '🔗 <a href="https://amzn.to/mouse">https://amzn.to/mouse</a>'),
            12: post(12, "2026-12-21T16:40:00+00:00",
                     '💵 Kit Meia<br/>💰 R&#036; 76<br/>com cupom:<br/>RESGATE O CUPOM<br/>'
                     '<a href="https://meli.la/meia">x</a>'),
            13: post(13, "2026-12-21T16:50:00+00:00",
                     'ACABOU DE CAIR! Lava Louças<br/>R&#036; 1655,08<br/>🎟 Cupom: LAVA50<br/>'
                     '<a href="https://meli.la/lava">x</a>'),
            14: post(14, "2026-12-21T16:55:00+00:00",
                     'Kabum<br/>R&#036; 999<br/><a href="https://aoferta.net/kabum">x</a>'),
            15: post(15, "2026-12-21T16:56:00+00:00",
                     'Fone<br/>R&#036; 50<br/><a href="https://s.shopee.com.br/x">x</a>'),
        }
        pagina = {"html": "".join(posts.values())}
        web = {"https://amzn.to/mouse": ("https://www.amazon.com.br/dp/B087CT8PWY?tag=outro-20", ""),
               "https://aoferta.net/kabum": ("https://www.kabum.com.br/produto/1", "")}
        abertos = []
        def falso_baixar(u):
            abertos.append(u)
            return ("", pagina["html"]) if "t.me/s/" in u else web.get(u, (u, ""))
        original, bot.baixar = bot.baixar, falso_baixar
        self.addCleanup(setattr, bot, "baixar", original)
        tg = FalsoTelegram()
        agora = datetime(2026, 12, 21, 14, 0, tzinfo=bot.FUSO)  # 17h UTC

        # Amazon entra com o nosso código; mesmo mouse nos 3 canais entra 1 vez só
        self.assertEqual(bot.buscar_fontes(tg, self.db, -100, agora), 1)
        linha = self.db.execute("SELECT link,titulo,preco,cupom,foto FROM ofertas").fetchone()
        self.assertEqual(linha, ("https://www.amazon.com.br/dp/B087CT8PWY?tag=m77tech-20", "Mouse G203",
                                 "R$ 104,30", "GAMER10", "https://cdn.telesco.pe/11.jpg"))
        self.assertFalse([u for u in abertos if "meli.la" in u or "shopee" in u])  # ML/Shopee nem abre
        self.assertEqual(bot.buscar_fontes(tg, self.db, -100, agora), 0)  # rodada seguinte: nada repetido

        # só ML vira sugestão (Shopee e Kabum não), com cupom primeiro; "RESGATE" não é código
        self.assertEqual(bot.enviar_sugestoes(tg, self.db, 111, agora), 2)
        self.assertIn("LAVA50", tg.enviadas[0][1])
        self.assertIn("Kit Meia", tg.enviadas[1][1])
        self.assertIn(bot.RESGATE, tg.enviadas[1][1])
        self.assertEqual(bot.enviar_sugestoes(tg, self.db, 111, agora), 0)  # não manda 2 vezes

        # você responde a sugestão com o seu link -> entra na fila como sua (sai primeiro)
        self.db.execute("UPDATE sugestoes SET msg_id=500 WHERE origem LIKE '%/13'")
        sugestao = {"message_id": 500, "photo": [{"file_id": "p"}, {"file_id": "fotoG"}],  # como o Telegram manda
                    "caption": "💡 Lava Louças\n💵 R$ 1.655,08\n🎟 Cupom: LAVA50\n🔗 https://s.shopee.com.br/x\n\n↩️ Responda"}
        def de_voce(uid, texto, **extra):
            return {"update_id": uid, "message": {"text": texto, "from": {"id": 111},
                                                  "chat": {"type": "private", "id": 111}, **extra}}
        tg2 = FalsoTelegram([
            de_voce(8, "https://s.shopee.com.br/SOLTO"),                                   # link solto
            de_voce(9, "https://s.shopee.com.br/MEU", reply_to_message=sugestao),          # respondendo
            de_voce(10, "https://meli.la/TESTE", reply_to_message={"message_id": 1, "caption": "💡 Kit Samsung\n💵 R$ 1.168,00"}),
        ])
        bot.processar_mensagens(tg2, self.db, 111)
        self.assertIn("Responder", tg2.enviadas[0][1])            # explica em vez de pedir o formato
        self.assertIn("✅ Na fila: Lava Louças | R$ 1.655,08 | cupom LAVA50", tg2.enviadas[1][1])
        self.assertIn("✅ Na fila: Kit Samsung", tg2.enviadas[2][1])  # sugestão que o bot nem conhecia
        self.db.execute("DELETE FROM ofertas WHERE titulo='Kit Samsung'")
        bot.postar(tg2, self.db, -100, 4, range(24), agora, pausa=0)
        minha, mouse = [t for _, t in tg2.enviadas[-2:]]  # uma de cada loja
        self.assertIn("s.shopee.com.br/MEU", minha)
        self.assertIn("[foto fotoG]", minha)  # foto da própria sugestão
        self.assertIn("LAVA50", minha)
        self.assertIn("Mouse G203", mouse)
        self.db.execute("UPDATE ofertas SET postado=NULL WHERE cupom='GAMER10'")  # volta pra fila: usado no fim do teste

        # o canal de origem edita o post da Lava Louças pra "ESGOTADO" -> editamos o nosso post
        self.db.execute("UPDATE ofertas SET msg_id=777 WHERE origem LIKE '%/13'")
        pagina["html"] = pagina["html"].replace("ACABOU DE CAIR!", "❌ ESGOTADO")
        editados = []
        tg2.chamar = lambda metodo, **p: editados.append((metodo, p.get("message_id"), p.get("caption")))
        bot.buscar_fontes(tg2, self.db, -100, agora)
        self.assertEqual(editados[0][:2], ("editMessageCaption", "777"))
        self.assertTrue(editados[0][2].startswith("🚫 <b>ESGOTADO</b>"))
        bot.buscar_fontes(tg2, self.db, -100, agora)
        self.assertEqual(len(editados), 1)  # não edita de novo

        # outro canal avisa "cupom GAMER10 acabou" -> o mouse (ainda na fila) não é mais postado
        pagina["html"] += post(20, "2026-12-21T17:00:00+00:00", "Cupom GAMER10 acabou, galera")
        bot.buscar_fontes(tg2, self.db, -100, agora)
        self.assertEqual(bot.postar(FalsoTelegram(), self.db, -100, 5, range(24), agora, pausa=0), 0)

    def test_shopee_troca_o_link_pela_api(self):
        pedidos = []

        def urlopen(req, timeout):
            if b"productOfferV2" in req.data:
                return io.BytesIO(b'{"data":{"productOfferV2":{"nodes":[{"sales":7,"priceMin":"60"}]}}}')
            pedidos.append(req)
            return io.BytesIO(respostas.pop(0))

        paginas = {"https://s.shopee.com.br/a": "https://shopee.com.br/opaanlp/11/22?utm_source=an_outro",
                   "https://s.shopee.com.br/b": "https://shopee.com.br/Fone-Bom-i.11.22?x=1",
                   "https://s.shopee.com.br/c": "https://shopee.com.br/product/11/33",
                   "https://s.shopee.com.br/m": "https://shopee.com.br/m/cupom-de-desconto"}
        agora = datetime(2026, 12, 30, 12, 0, tzinfo=bot.FUSO)
        posts = [(i, agora, f"Fone {c}\nR$ 50", [f"https://s.shopee.com.br/{c}"], None)
                 for i, c in enumerate("abcm", 1)]
        respostas = [b'{"errors":[{"message":"error [10000]: System Error"}]}',  # falha ao acaso: tenta de novo
                     b'{"data":{"generateShortLink":{"shortLink":"https://s.shopee.com.br/MEU"}}}',
                     b'{"errors":[{"message":"error [10020]: Invalid Signature"}],"data":null}']
        with mock.patch.dict(os.environ, SHOPEE_APP_ID="123", SHOPEE_SECRET="abc"), \
                mock.patch("urllib.request.urlopen", urlopen), mock.patch("time.time", lambda: 1000), \
                mock.patch.object(bot, "FONTES", ("X",)), mock.patch.object(bot, "ler_canal", lambda c: posts), \
                mock.patch.object(bot, "baixar", lambda u: (paginas[u], "")):
            self.assertEqual(bot.buscar_fontes(FalsoTelegram(), self.db, -100, agora), 1)
        self.assertEqual([r[0] for r in self.db.execute("SELECT link FROM ofertas")], ["https://s.shopee.com.br/MEU"])
        self.assertEqual(len(pedidos), 3)  # "b" é o mesmo produto de "a": nem chama a API de novo
        corpo = pedidos[0].data.decode()
        self.assertIn("https://shopee.com.br/product/11/22", corpo)
        self.assertNotIn("an_outro", corpo)
        assinatura = hashlib.sha256(("1231000" + corpo + "abc").encode()).hexdigest()
        self.assertEqual(pedidos[0].get_header("Authorization"),
                         f"SHA256 Credential=123, Timestamp=1000, Signature={assinatura}")
        # API recusou e página que não é produto: ignora (o privado é só do Mercado Livre)
        self.assertEqual(self.db.execute("SELECT COUNT(*) FROM sugestoes").fetchone()[0], 0)

    def test_cupom_da_shopee_sai_sozinho(self):
        agora = datetime(2026, 12, 30, 12, 0, tzinfo=bot.FUSO)
        full = "Novo Cupom Shopee Full\n\n🎟 15% OFF, limite R$15\n\n✅ Resgate aqui: https://s.shopee.com.br/c\n\n"
        textos = [
            "🔥 Cupom Shopee\n\n🎟️ R$ 5 OFF em R$ 25: 4FFD3Z3MBR0\n\n✅ Resgate aqui\nhttps://s.shopee.com.br/w\n\n#anuncio",
            "NOVO CUPOM SHOPEE!\n🎟️ 4FFD3Z3MBR0\nR$5 acima de R$25!\n👉 https://s.shopee.com.br/w",  # o mesmo cupom
            full + "(ANUNCIO)\n🏆Amazon prime\nhttps://amzn.to/outro",
            "Cupons Shopee\nhttps://s.shopee.com.br/c",                     # não diz qual é o cupom
            "Novo Cupom Mercado Livre\nR$ 20 OFF: MELI20\nhttps://meli.la/x",  # outra loja
            "Cupom Shopee\nR$ 9 OFF\nhttps://s.shopee.com.br/x",            # página que não reconhece
        ]
        posts = [(i, agora, t, bot.re.findall(r"https://\S+", t), "https://foto") for i, t in enumerate(textos, 1)]
        paginas = {"w": "https://shopee.com.br/user/voucher-wallet?utm_source=an_outro", "x": "https://shopee.com.br/live",
                   "c": "https://shopee.com.br/m/cupom-de-desconto?utm_source=an_outro"}

        def urlopen(req, timeout):
            nosso = "CARTEIRA" if b"voucher-wallet" in req.data else "PAGINA"
            self.assertNotIn(b"an_outro", req.data)
            return io.BytesIO(b'{"data":{"generateShortLink":{"shortLink":"https://s.shopee.com.br/%s"}}}' % nosso.encode())

        with mock.patch.dict(os.environ, SHOPEE_APP_ID="123", SHOPEE_SECRET="abc"), \
                mock.patch("urllib.request.urlopen", urlopen), \
                mock.patch.object(bot, "FONTES", ("X",)), mock.patch.object(bot, "ler_canal", lambda c: posts), \
                mock.patch.object(bot, "baixar", lambda u: (paginas[u[-1]], "")):
            self.assertEqual(bot.buscar_fontes(FalsoTelegram(), self.db, -100, agora), 2)
        self.db.execute("INSERT INTO ofertas(link,titulo,fonte) VALUES('https://s.shopee.com.br/1','Fone','X')")
        tg = FalsoTelegram()
        bot.postar(tg, self.db, -100, 4, range(24), agora, pausa=0)
        self.assertEqual(len(tg.enviadas), 3)
        self.assertIn("Fone", tg.enviadas[0][1])  # o cupom não tira a vez do produto da Shopee
        enviados = [t for _, t in tg.enviadas]
        self.assertIn("🚨 <b>CUPOM SHOPEE</b>\n\n🎟️ R$ 5 OFF em R$ 25: <code>4FFD3Z3MBR0</code>\n"
                      "👉 https://s.shopee.com.br/CARTEIRA", enviados)
        self.assertIn("🚨 <b>NOVO CUPOM SHOPEE FULL</b>\n\n🎟 15% OFF, limite R$15\n"
                      "👉 https://s.shopee.com.br/PAGINA", enviados)
        # avisaram que acabou: o post do cupom é marcado
        self.db.execute("UPDATE ofertas SET msg_id=9 WHERE cupom='4FFD3Z3MBR0'")
        tg.chamar = mock.Mock()
        bot.marcar_esgotado(tg, self.db, -100, "Y/1", "Cupom 4FFD3Z3MBR0 acabou")
        self.assertIn("ESGOTADO", tg.chamar.call_args.kwargs["caption"])

        # encaminhado por você: o título é da loja certa
        bot.enfileirar_cupons(self.db, "Cupons Shopee\nFEST4 👉 R$20 OFF")
        link, titulo = self.db.execute("SELECT link,titulo FROM ofertas ORDER BY id DESC").fetchone()
        self.assertTrue(bot.formatar(titulo, "", "", link).startswith("🚨 <b>CUPONS SHOPEE</b>"))

    def test_shopee_mais_vendido_sai_primeiro(self):
        agora = datetime(2026, 12, 30, 12, 0, tzinfo=bot.FUSO)
        # item: (vendas, preço na loja)
        loja = {1: (5, 60), 2: (900, 60), 3: (40, 60), 4: (99999, 1999), 5: None}
        posts = [(i, agora, f"Produto {i}\nR$ 50", [f"https://s.shopee.com.br/{i}"], None) for i in loja]

        def api(consulta):
            item = int(re.search(r"(?:itemId:|product/9/)(\d+)", consulta)[1])
            if "generateShortLink" in consulta:
                return {"generateShortLink": {"shortLink": f"https://s.shopee.com.br/N{item}"}}
            return loja[item] and {"productOfferV2": {"nodes": [{"sales": loja[item][0], "priceMin": str(loja[item][1])}]}}

        with mock.patch.dict(os.environ, SHOPEE_APP_ID="123"), mock.patch.object(bot, "shopee_api", api), \
                mock.patch.object(bot, "FONTES", ("X",)), mock.patch.object(bot, "ler_canal", lambda c: posts), \
                mock.patch.object(bot, "baixar", lambda u: (f"https://shopee.com.br/product/9/{u[-1]}", "")):
            self.assertEqual(bot.buscar_fontes(FalsoTelegram(), self.db, -100, agora), 4)  # 4: R$ 50 por um de R$ 1.999
        # campeão de vendas, mas de 5h atrás: o preço pode ter mudado, espera as novas
        self.db.execute("INSERT INTO ofertas(link,titulo,fonte,criado,vendas) VALUES"
                        "('https://s.shopee.com.br/N6','Produto 6','X','2026-12-30T07:00:00-03:00',5000)")
        tg = FalsoTelegram()
        for _ in range(5):
            bot.postar(tg, self.db, -100, 1, range(24), agora, pausa=0)
        self.assertEqual([re.search(r"Produto (\d)", t)[1] for _, t in tg.enviadas], ["2", "3", "1", "5", "6"])

    def test_canais_so_da_amazon(self):
        agora = datetime(2026, 12, 30, 12, 0, tzinfo=bot.FUSO)
        az = "https://www.amazon.com.br/dp/B00000000"
        textos = [
            ("PREÇÃO! 🔥\n\nCreatina Max 300g\n\n🔥 Por: R$ 41,00 via Pix\n🔥 Por: R$ 45 parcelado", az + "1"),
            ("💥 Mouse Sem Fio HP 150\n\n❌ De: R$99,00\n✅ Por: R$53,90", az + "2"),
            ("💥 Pepinos em Conserva 440g\n\n✅ Por: R$17,00", az + "3"),                        # fora do tema
            ("CORRE\n\nWhey 1kg\n\nDe R$ 219 por R$ 127\nSelecione: Programe e Poupe", az + "4"),  # só com assinatura
            ("💥 Mouse Gamer\n\n✅ Por: R$50,00", "https://s.shopee.com.br/1"),                  # só Amazon
            ("💥 Teclado\n\n✅ Por: R$50,00", "https://meli.la/1"),                              # nem sugestão
        ]
        posts = [(i, agora, t, [l], None) for i, (t, l) in enumerate(textos, 1)]
        with mock.patch.object(bot, "FONTES", ()), mock.patch.object(bot, "FONTES_AMAZON", ("A",)), \
                mock.patch.object(bot, "ler_canal", lambda c: posts):
            self.assertEqual(bot.buscar_fontes(FalsoTelegram(), self.db, -100, agora), 2)
        self.assertEqual(self.db.execute("SELECT titulo,preco,vendas FROM ofertas").fetchall(),
                         [("Creatina Max 300g", "R$ 41,00", "0"), ("Mouse Sem Fio HP 150", "R$ 53,90", "1")])
        self.assertEqual(self.db.execute("SELECT COUNT(*) FROM sugestoes").fetchone()[0], 0)

    def test_mais_vendidos_completam_a_fila(self):
        agora = datetime(2026, 12, 30, 12, 0, tzinfo=bot.FUSO)
        ids = iter(range(1, 1000))

        def no(vendas, **extra):
            i = next(ids)
            return {"shopId": 9, "itemId": i, "productName": f"Item {vendas}", "sales": vendas, "priceMin": "50",
                    "priceMax": "50", "priceDiscountRate": 30, "ratingStar": "4.9", "shopType": [1],
                    "imageUrl": "https://foto", "offerLink": f"https://s.shopee.com.br/T{i}", **extra}

        nodes = [no(200), no(900, priceMax="80"), no(9999, shopType=[2]), no(9998, ratingStar="4.1"),
                 no(9997, priceDiscountRate=0), no(5), no(300)]
        with mock.patch.object(bot, "shopee_api", lambda c: {"productOfferV2": {"nodes": nodes}}):
            self.assertEqual(bot.mais_vendidos(self.db, agora), 3)  # os ruins ficam de fora, e nenhum repete
            self.assertEqual(bot.mais_vendidos(self.db, agora), 0)
        with mock.patch.object(bot, "shopee_api", lambda c: None):  # API fora do ar
            self.assertEqual(bot.mais_vendidos(self.db, agora), 0)
        self.assertEqual(self.db.execute("SELECT titulo,preco FROM ofertas ORDER BY id").fetchall(),
                         [("Item 900", "a partir de R$ 50,00"), ("Item 300", "R$ 50,00"), ("Item 200", "R$ 50,00")])
        # promo dos canais passa na frente, mesmo vendendo menos
        self.db.execute("INSERT INTO ofertas(link,titulo,fonte,criado,vendas) VALUES"
                        "('https://s.shopee.com.br/P','Promo','X','2026-12-30T11:50:00-03:00',3)")
        tg = FalsoTelegram()
        bot.postar(tg, self.db, -100, 1, range(24), agora, pausa=0)
        self.assertIn("Promo", tg.enviadas[0][1])

    def test_leva_de_4_reveza_as_lojas(self):
        for link in ["https://s.shopee.com.br/%d" % i for i in range(1, 8)] + [
                "https://www.amazon.com.br/dp/%d" % i for i in range(1, 4)]:
            self.db.execute("INSERT INTO ofertas(link,titulo,fonte) VALUES(?,'x','X')", (link,))
        self.db.execute("INSERT INTO ofertas(link,titulo) VALUES('https://meli.la/1','x')")  # você aprovou
        self.db.execute("INSERT INTO sugestoes(origem,titulo,link,criado) VALUES('X/1','x','https://shope.ee/1','2026-12-30')")
        agora, levas = datetime(2026, 12, 30, 12, tzinfo=bot.FUSO), []
        for _ in range(4):
            tg = FalsoTelegram()
            bot.postar(tg, self.db, -100, 4, range(24), agora, pausa=0)
            levas.append([t.split("https://")[1][:9] + t[-1] for _, t in tg.enviadas])
        self.assertEqual(levas, [["s.shopee.7", "www.amazo3", "meli.la/11", "s.shopee.6"],
                                 ["s.shopee.5", "www.amazo2", "s.shopee.4", "www.amazo1"],
                                 ["s.shopee.3", "s.shopee.2", "s.shopee.1"], []])  # acabou a Amazon: a Shopee completa
        # sugestão da Shopee que já estava guardada no banco também não vai pro privado
        self.assertEqual(bot.enviar_sugestoes(FalsoTelegram(), self.db, 111, agora), 0)

    def test_oferta_vencida_na_fila_volta(self):
        agora = datetime(2026, 12, 22, 12, 0, tzinfo=bot.FUSO)
        originais = bot.ler_canal, bot.FONTES
        self.addCleanup(lambda: (setattr(bot, "ler_canal", originais[0]), setattr(bot, "FONTES", originais[1])))
        bot.FONTES = ("X",)
        link = "https://www.amazon.com.br/dp/B0FPGF9J2J"
        bot.ler_canal = lambda c: [(1, agora, "PS5\nR$ 3000", [link], None)]
        self.db.execute("INSERT INTO ofertas(link,titulo,expira,fonte) VALUES(?,'PS5 ontem','2026-12-21','X')",
                        (f"{link}?tag={bot.AMAZON_TAG}",))
        self.assertEqual(bot.buscar_fontes(FalsoTelegram(), self.db, -100, agora), 1)
        bot.ler_canal = lambda c: [(2, agora, "PS5 de novo\nR$ 3100", [link], None)]
        self.assertEqual(bot.buscar_fontes(FalsoTelegram(), self.db, -100, agora), 0)  # já na fila hoje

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
        self.db.execute("DELETE FROM ofertas WHERE link LIKE 'cupons:%'")  # o post dos cupons tem teste próprio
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

    def test_telegram_demorou_a_responder(self):
        pedidos = []

        def urlopen(req, timeout):
            pedidos.append(req)
            if len(pedidos) == 1:
                raise TimeoutError("The read operation timed out")
            return io.BytesIO(b'{"result": [7]}')

        with mock.patch("urllib.request.urlopen", urlopen), mock.patch("time.sleep"):
            self.assertEqual(bot.Telegram("x").chamar("getUpdates"), [7])  # tentou de novo
            pedidos.clear()
            self.assertEqual(bot.Telegram("x").chamar("sendMessage", text="oi"), {})
            self.assertEqual(len(pedidos), 1)  # envio não repete: sairia duplicado


if __name__ == "__main__":
    unittest.main()
