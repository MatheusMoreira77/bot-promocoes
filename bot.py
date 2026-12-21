"""Bot de promoções para Telegram.

Roda UMA vez e sai (ideal para GitHub Actions a cada 15 min):
  1) lê as mensagens que você mandou no privado do bot e coloca as ofertas na fila;
  2) posta algumas ofertas da fila no grupo.

Só usa a biblioteca padrão do Python (nada para instalar).
"""
import html
import json
import os
import re
import sqlite3
import sys
import time
import unicodedata
import urllib.error
import urllib.parse
import urllib.request
from datetime import datetime, timedelta, timezone

DB = "estado.db"
FUSO = timezone(timedelta(hours=-3))  # horário de Brasília

# Só aceita links dessas lojas (evita postar lixo por engano). Pode editar.
HOSTS_OK = (
    "shope.ee", "shopee.com.br",
    "amzn.to", "amazon.com.br",
    "mercadolivre.com.br", "mercadolivre.com", "meli.la",
)

AJUDA = (
    "Como usar:\n"
    "1) Oferta avulsa (uma por linha; pode mandar com foto):\n"
    "link | título | preço | cupom\n\n"
    "2) Catálogo (uma vez por produto; pode mandar com foto):\n"
    "/add link | título | marca | preço | preço de (opcional)\n"
    "Ex: /add https://meli.la/xxx | Kérastase Elixir 100ml | Kerastase | 269,90 | 289,90\n\n"
    "3) Cupons do dia: encaminhe a mensagem de cupons (🎟️ CODIGO 👉 R$20 OFF).\n"
    "O bot aplica nos produtos da mesma marca e põe na fila.\n\n"
    "Comandos: /fila, /catalogo, /ajuda"
)

# Títulos chamativos (escolhidos pelo título, para variar entre posts)
ABERTURAS = ("🔥", "🚨", "⚡", "💥")
DINHEIRO_RE = re.compile(r"^(R\$)?\s*[\d.,]+$")
# "de R$ 289,90 por R$ 249,90 com cupom (-14%)", gerado por aplicar_cupons
DE_POR_RE = re.compile(r"de (R\$ [\d.,]+) por (R\$ [\d.,]+).*?(\(-\d+%\))")
DIAS_SEM_REPETIR = 3  # o mesmo produto não volta ao canal antes disso

# "🎟️ CODIGO 👉 R$20 OFF" ou "15% OFF", com "Compra mín.: R$229" opcional logo depois
CUPOM_RE = re.compile(
    r"([A-Z0-9]{3,})\s*👉\s*(?:R\$\s*([\d.,]+)|(\d+)\s*%)\s*OFF"
    r"(?:\s*Compra\s+m[ií]n\.?:?\s*R\$\s*([\d.,]+))?", re.I)


def carregar_env(caminho=".env"):
    """Lê o arquivo .env local (no GitHub as variáveis vêm dos Secrets)."""
    if not os.path.exists(caminho):
        return
    with open(caminho, encoding="utf-8") as f:
        for linha in f:
            linha = linha.strip()
            if linha and not linha.startswith("#") and "=" in linha:
                k, v = linha.split("=", 1)
                os.environ.setdefault(k.strip(), v.strip().strip('"'))


class Telegram:
    """Cliente mínimo da API de bots do Telegram."""

    def __init__(self, token):
        self.base = f"https://api.telegram.org/bot{token}/"

    def chamar(self, metodo, **params):
        dados = urllib.parse.urlencode(params).encode()
        for _ in range(3):
            try:
                req = urllib.request.Request(self.base + metodo, data=dados)
                with urllib.request.urlopen(req, timeout=30) as r:
                    return json.load(r)["result"]
            except urllib.error.HTTPError as e:
                try:
                    corpo = json.loads(e.read() or b"{}")
                except ValueError:
                    corpo = {}
                if e.code == 429:  # muitas mensagens: espera e tenta de novo
                    time.sleep(corpo.get("parameters", {}).get("retry_after", 5) + 1)
                    continue
                # (mensagem própria para nunca vazar o token em logs)
                raise RuntimeError(f"Telegram {e.code} em {metodo}: {corpo.get('description')}")
            except urllib.error.URLError:
                time.sleep(2)
        raise RuntimeError(f"Telegram indisponível em {metodo}")


def abrir_db(caminho=DB):
    db = sqlite3.connect(caminho)
    db.execute(
        "CREATE TABLE IF NOT EXISTS ofertas("
        "id INTEGER PRIMARY KEY AUTOINCREMENT, link TEXT UNIQUE, titulo TEXT,"
        "preco TEXT, cupom TEXT, criado TEXT, postado TEXT)"
    )
    db.execute("CREATE TABLE IF NOT EXISTS meta(chave TEXT PRIMARY KEY, valor TEXT)")
    db.execute(
        "CREATE TABLE IF NOT EXISTS catalogo(link TEXT PRIMARY KEY, titulo TEXT, marca TEXT,"
        "preco REAL, preco_de REAL, foto TEXT)")
    for col in ("foto", "expira"):  # colunas novas na fila que já existe no GitHub
        try:
            db.execute(f"ALTER TABLE ofertas ADD COLUMN {col} TEXT")
        except sqlite3.OperationalError:
            pass  # já existe
    db.commit()
    return db


def valor(txt):
    """'R$ 1.299,90' / '269,90' / '99.90' -> float (ou None)."""
    s = re.sub(r"[^\d.,]", "", txt or "")
    if "," in s:
        s = s.replace(".", "").replace(",", ".")
    elif not re.search(r"\.\d{2}$", s):
        s = s.replace(".", "")
    try:
        return float(s)
    except ValueError:
        return None


def reais(v):
    return "R$ " + f"{v:,.2f}".replace(",", "X").replace(".", ",").replace("X", ".")


def _norm(s):
    """'Kérastase' -> 'KERASTASE' (para ligar marca ao código do cupom)."""
    s = unicodedata.normalize("NFKD", s or "")
    return "".join(c for c in s if c.isalnum() and c.isascii()).upper()


def adicionar_catalogo(db, resto, foto):
    """/add link | título | marca | preço | preço de"""
    partes = [p.strip() for p in resto.split("|")]
    if len(partes) < 4:
        return "Formato: /add link | título | marca | preço | preço de (opcional)"
    dados, erro = interpretar(f"{partes[0]} | {partes[1]}")
    if erro:
        return f"❌ {erro}"
    preco = valor(partes[3])
    de = valor(partes[4]) if len(partes) > 4 else None
    if not preco or not _norm(partes[2]):
        return "❌ faltou a marca ou o preço"
    db.execute(
        "INSERT INTO catalogo(link,titulo,marca,preco,preco_de,foto) VALUES(?,?,?,?,?,?) "
        "ON CONFLICT(link) DO UPDATE SET titulo=excluded.titulo, marca=excluded.marca,"
        " preco=excluded.preco, preco_de=excluded.preco_de,"
        " foto=COALESCE(excluded.foto, catalogo.foto)",  # mandar de novo sem foto mantém a antiga
        (dados[0], dados[1], partes[2], preco, de, foto))
    db.commit()
    return f"✅ No catálogo: {dados[1]} ({reais(preco)})" + (" com foto" if foto else "")


def aplicar_cupons(db, texto, agora=None):
    """Lê os cupons da mensagem e enfileira o melhor preço de cada produto da mesma marca."""
    agora = agora or datetime.now(FUSO)
    cupons = [(c.upper(), valor(rs), int(pct) if pct else None, valor(mn) or 0)
              for c, rs, pct, mn in CUPOM_RE.findall(texto)]
    produtos = db.execute("SELECT link,titulo,marca,preco,preco_de,foto FROM catalogo").fetchall()
    melhor = {}  # link -> (preço final, código, produto)
    for codigo, rs, pct, minimo in cupons:
        for p in produtos:
            marca = _norm(p[2])
            if marca and marca in _norm(codigo) and p[3] >= minimo:
                final = max(p[3] - (rs if rs else p[3] * pct / 100), 0)
                if p[0] not in melhor or final < melhor[p[0]][0]:
                    melhor[p[0]] = (final, codigo, p)
    limite = (agora - timedelta(days=DIAS_SEM_REPETIR)).isoformat(timespec="seconds")
    usados, recentes = {}, 0
    for final, codigo, (link, titulo, _, preco, de, foto) in melhor.values():
        base = de if de and de > preco else preco
        texto_preco = f"de {reais(base)} por {reais(final)} com cupom (-{round((1 - final / base) * 100)}%)"
        cur = db.execute(
            "INSERT INTO ofertas(link,titulo,preco,cupom,criado,foto,expira) VALUES(?,?,?,?,?,?,?) "
            "ON CONFLICT(link) DO UPDATE SET titulo=excluded.titulo, preco=excluded.preco,"
            " cupom=excluded.cupom, criado=excluded.criado, foto=excluded.foto,"
            " expira=excluded.expira, postado=NULL "
            "WHERE ofertas.postado IS NULL OR ofertas.postado < ?",
            (link, titulo, texto_preco, codigo, agora.isoformat(timespec="seconds"), foto,
             agora.date().isoformat(), limite))
        if cur.rowcount:
            usados[codigo] = usados.get(codigo, 0) + 1
        else:
            recentes += 1
    db.commit()
    linhas = [f"✅ {c} → {usados[c]} produto(s) na fila" if c in usados
              else f"⚠️ {c} → nenhum produto (marca fora do catálogo, preço abaixo do mínimo ou outro cupom foi melhor)"
              for c, *_ in cupons]
    if recentes:
        linhas.append(f"⏸️ {recentes} produto(s) já postados nos últimos {DIAS_SEM_REPETIR} dias")
    return "\n".join(linhas)


def interpretar(linha):
    """'link | título | preço | cupom' -> (dados, None) ou (None, erro)."""
    partes = [p.strip() for p in linha.split("|")]
    if len(partes) < 2 or not partes[1]:
        return None, "faltou o título (formato: link | título | preço | cupom)"
    link, titulo = partes[0], partes[1]
    preco = partes[2] if len(partes) > 2 else ""
    cupom = partes[3] if len(partes) > 3 else ""
    if not re.search(r"\d", preco) and DINHEIRO_RE.match(cupom):
        preco, cupom = cupom, ""  # mandou "link | título | marca | preço" sem o /add
    host = urllib.parse.urlparse(link).hostname or ""
    if not link.startswith("https://") or not any(
        host == h or host.endswith("." + h) for h in HOSTS_OK
    ):
        return None, "link inválido ou de loja não permitida"
    return (link, titulo[:150], preco[:40], cupom[:40]), None


def formatar(titulo, preco, cupom, link):
    """Texto final da oferta (HTML do Telegram)."""
    abertura = ABERTURAS[sum(map(ord, titulo)) % len(ABERTURAS)]
    linhas = [abertura + " <b>" + html.escape(titulo) + "</b>", ""]
    de_por = DE_POR_RE.search(preco or "")
    if de_por:
        linhas.append(f"💵 <s>{de_por[1]}</s> por <b>{de_por[2]}</b> {de_por[3]}")
    elif DINHEIRO_RE.match(preco or "") and valor(preco):
        linhas.append("💵 <b>" + reais(valor(preco)) + "</b>")
    elif preco:
        linhas.append("💵 " + html.escape(preco))
    if cupom:
        linhas.append("🎟 Cupom: <code>" + html.escape(cupom) + "</code>")  # toque copia
    linhas += ["🛒 " + html.escape(link), "", "<i>#publi · link de afiliado</i>"]
    return "\n".join(linhas)


def _meta(db, chave, padrao=None):
    r = db.execute("SELECT valor FROM meta WHERE chave=?", (chave,)).fetchone()
    return r[0] if r else padrao


def processar_mensagens(tg, db, dono_id):
    """Lê o privado do bot e enfileira as ofertas do dono."""
    offset = int(_meta(db, "offset", 0))
    updates = tg.chamar("getUpdates", offset=offset, timeout=0,
                        allowed_updates=json.dumps(["message"]))
    novo_offset = offset
    for up in updates:
        novo_offset = up["update_id"] + 1
        m = up.get("message") or {}
        # só aceita mensagens PRIVADAS do dono (ninguém mais enfileira nada)
        if m.get("chat", {}).get("type") != "private" or m.get("from", {}).get("id") != dono_id:
            continue
        texto = (m.get("text") or m.get("caption") or "").strip()  # foto vem com "caption"
        foto = m["photo"][-1]["file_id"] if m.get("photo") else None  # maior tamanho
        if not texto:
            continue
        if texto.startswith(("/start", "/ajuda")):
            resposta = AJUDA
        elif texto.startswith("/fila"):
            n = db.execute("SELECT COUNT(*) FROM ofertas WHERE postado IS NULL AND"
                           " (expira IS NULL OR expira >= ?)",
                           (datetime.now(FUSO).date().isoformat(),)).fetchone()[0]
            resposta = f"Na fila: {n} oferta(s)."
        elif texto.startswith("/catalogo"):
            itens = db.execute("SELECT marca,titulo,preco FROM catalogo ORDER BY marca").fetchall()
            resposta = "\n".join(f"• {m_} | {t[:40]} | {reais(p)}" for m_, t, p in itens) or "Catálogo vazio."
        elif texto.startswith("/add"):
            resposta = adicionar_catalogo(db, texto[4:], foto)
        elif CUPOM_RE.search(texto):
            resposta = aplicar_cupons(db, texto)
        else:
            ok, avisos = 0, []
            for linha in texto.splitlines():
                if not linha.strip():
                    continue
                dados, erro = interpretar(linha)
                if erro:
                    avisos.append(f"❌ {linha[:40]}… → {erro}")
                    continue
                agora = datetime.now(FUSO).isoformat(timespec="seconds")
                cur = db.execute(
                    "INSERT OR IGNORE INTO ofertas(link,titulo,preco,cupom,criado,foto) VALUES(?,?,?,?,?,?)",
                    (*dados, agora, foto))
                if cur.rowcount:
                    ok += 1
                    foto = None  # a foto vale só para a primeira oferta da mensagem
                else:
                    avisos.append(f"⚠️ {dados[1][:40]}… já estava na fila/postada")
            db.commit()
            resposta = f"✅ {ok} oferta(s) na fila." + ("\n" + "\n".join(avisos) if avisos else "")
        tg.chamar("sendMessage", chat_id=dono_id, text=resposta)
    if novo_offset != offset:
        db.execute("INSERT OR REPLACE INTO meta(chave,valor) VALUES('offset',?)", (str(novo_offset),))
        db.commit()


def postar(tg, db, grupo_id, max_posts, horas, agora=None, pausa=3, intervalo=0):
    """Posta até max_posts ofertas da fila, só nas horas escolhidas e com intervalo mínimo (minutos)."""
    agora = agora or datetime.now(FUSO)
    if agora.hour not in horas:
        print(f"Fora do horário de postagem ({agora.hour}h).")
        return 0
    ultimo = db.execute("SELECT MAX(postado) FROM ofertas").fetchone()[0]
    if ultimo and agora - datetime.fromisoformat(ultimo) < timedelta(minutes=intervalo):
        print("Ainda no intervalo entre posts.")
        return 0
    # cupom do dia: oferta com "expira" de ontem não é mais postada
    pendentes = db.execute(
        "SELECT id,titulo,preco,cupom,link,foto FROM ofertas WHERE postado IS NULL"
        " AND (expira IS NULL OR expira >= ?) ORDER BY id LIMIT ?",
        (agora.date().isoformat(), max_posts)).fetchall()
    for i, (oid, titulo, preco, cupom, link, foto) in enumerate(pendentes):
        if i:
            time.sleep(pausa)  # respeita o limite do Telegram
        texto = formatar(titulo, preco, cupom, link)
        if foto:
            tg.chamar("sendPhoto", chat_id=grupo_id, photo=foto, caption=texto, parse_mode="HTML")
        else:
            tg.chamar("sendMessage", chat_id=grupo_id, parse_mode="HTML", text=texto)
        db.execute("UPDATE ofertas SET postado=? WHERE id=?",
                   (agora.isoformat(timespec="seconds"), oid))
        db.commit()
    print(f"Postadas: {len(pendentes)}")
    return len(pendentes)


def descobrir(tg):
    """Mostra os IDs de chats/pessoas que falaram com o bot (para configurar)."""
    ups = tg.chamar("getUpdates", timeout=0)
    if not ups:
        print("Nada encontrado. Mande 'oi' ao bot no privado e uma mensagem no grupo, e rode de novo.")
    vistos = set()
    for up in ups:
        # também lê avisos de "fui adicionado" e posts de canal, que trazem o ID do chat
        m = up.get("message") or up.get("channel_post") or up.get("my_chat_member") or {}
        chat, de = m.get("chat", {}), m.get("from", {})
        item = (chat.get("id"), chat.get("type"), chat.get("title") or chat.get("first_name"), de.get("id"))
        if item not in vistos:
            vistos.add(item)
            print(f"chat_id={item[0]}  tipo={item[1]}  nome={item[2]}  id_da_pessoa={item[3]}")


def main():
    carregar_env()
    token = os.environ.get("BOT_TOKEN", "").strip()  # tira Enter/espaço colados por engano
    if not token:
        sys.exit("Falta BOT_TOKEN (veja o .env.example).")
    tg = Telegram(token)
    if "--descobrir" in sys.argv:
        return descobrir(tg)
    try:
        dono = int(os.environ["DONO_ID"])
        grupo = int(os.environ["GRUPO_ID"])
    except (KeyError, ValueError):
        sys.exit("Faltam DONO_ID e GRUPO_ID (rode: python bot.py --descobrir).")
    max_posts = int(os.environ.get("MAX_POR_RODADA", 1))
    # rodada a cada 15 min: dentro de cada hora escolhida sai 1 post por rodada (~4 por horário)
    intervalo = int(os.environ.get("INTERVALO_MIN", 10))
    horas = {int(h) for h in os.environ.get("HORARIOS", "9,12,15,17").split(",")}
    db = abrir_db()
    processar_mensagens(tg, db, dono)
    postar(tg, db, grupo, max_posts, horas, intervalo=intervalo)


if __name__ == "__main__":
    try:
        main()
    except RuntimeError as e:
        sys.exit(f"Erro: {e}")
