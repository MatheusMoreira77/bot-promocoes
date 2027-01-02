"""Bot de promoções para Telegram.

Roda UMA vez e sai (ideal para GitHub Actions a cada 10 min):
  1) lê as mensagens que você mandou no privado do bot e coloca as ofertas na fila;
  2) posta algumas ofertas da fila no grupo.

Só usa a biblioteca padrão do Python (nada para instalar).
"""
import hashlib
import html
import json
import os
import random
import re
import sqlite3
import sys
import textwrap
import time
import unicodedata
import urllib.error
import urllib.parse
import urllib.request
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta, timezone

DB = "estado.db"
FUSO = timezone(timedelta(hours=-3))  # horário de Brasília

# Só aceita links dessas lojas (evita postar lixo por engano). Pode editar.
HOSTS_OK = (
    "shope.ee", "shopee.com.br",
    "amzn.to", "amazon.com.br",
    "mercadolivre.com.br", "mercadolivre.com", "meli.la",
)

# Canais públicos de onde o bot pega ofertas sozinho, trocando o link pelo nosso
FONTES = ("Fraguas84Oficial", "PoisonPromos", "HardTecPromocoes")
# Canais de onde só pegamos ofertas da Amazon, e só dos assuntos do canal (TECH_RE e VIDA_RE)
FONTES_AMAZON = ("ofertasdodia", "promotop", "xetdaspromocoes")
AMAZON_TAG = "m77tech-20"
# foco do canal: tecnologia, games e eletro
TECH_RE = re.compile(
    r"\b(?:monitor|mouse|mousepad|teclado|headset|headphone|fones?|earbuds|notebook|laptop|chromebook|pc|ssd|hd|nvme|pen ?drive"
    r"|cart[ãa]o de mem[óo]ria|mem[óo]ria ram|processador|ryzen|placa|geforce|rtx|radeon|water ?cooler|air cooler|gabinete|webcam"
    r"|microfone|impressora|roteador|wi-?fi|hub|usb|cabo|carregador|power ?bank|celular|smartphone|iphone|galaxy|xiaomi|redmi"
    r"|poco|motorola|moto g\d*|tablet|ipad|kindle|echo|alexa|smart\w*|tv|soundbar|caixa de som|bluetooth|projetor|c[âa]mera|drone"
    r"|gamer|ps[45]|playstation|xbox|nintendo|switch|controle|console|robô|aspirador|air ?fryer|fritadeira|micro-?ondas"
    r"|ventilador|ar.condicionado|cafeteira|liquidificador|forno|geladeira|lavadora|parafusadeira|furadeira)\b", re.I)
# também entra, mas sem ser o foco: treino e autocuidado
VIDA_RE = re.compile(
    r"\b(?:creatina|whey|prote[íi]na|yopro|pr[ée].treino|halter(?:es)?|treino|academia|fitness|muscula[çc][ãa]o|corrida|bicicleta"
    r"|esteira|yoga|chuteira|t[êe]nis|garrafa|squeeze|stanley|barbeador|aparador|depilador|secador|protetor solar|hidratante"
    r"|s[ée]rum|perfume|eau de \w+|desodorante|shampoo|condicionador|sabonete|skincare|escova)\b", re.I)
# preço que só vale com condição (assinatura, levar várias...), ou que o próprio canal diz que está caro
CONDICAO_RE = re.compile(r"recorr[êe]ncia|programe e poupe|compra m[íi]nima|\badicione \d|R\$\s*[\d.,]+\s*cada"
                         r"|acima do pre[çc]o comum", re.I)
# mais vendidos da Shopee: o que buscar (3 de tecnologia para 1 de treino/autocuidado)
MAIS_VENDIDOS = "mais vendidos"
BUSCAS_TECH = ("monitor gamer", "teclado mecanico", "headset gamer", "jbl", "soundcore", "ugreen", "samsung galaxy",
               "motorola", "smart tv", "ssd", "placa mae", "cadeira gamer", "mouse gamer", "roteador tp-link", "havit",
               "fone bluetooth", "power bank", "smartwatch", "mondial", "controle gamer")
BUSCAS_VIDA = ("creatina", "whey protein", "garrafa termica", "tenis corrida", "protetor solar facial",
               "barbeador eletrico", "hidratante facial", "corda de pular", "mochila academia")
# ML não dá pra trocar sozinho: vira sugestão no seu privado (você responde com o seu link)
SUGERIR = ("meli.la", "mercadolivre")
MAX_SUGESTOES = 10  # por hora
# "ACABOU DE CAIR", "esgota rápido" e "encerra hoje" são chamadas de oferta, não aviso de fim
ESGOTOU_RE = re.compile(r"esgot(?:ad|ou)|\bacabou\b(?!\s+de\b)|encerrad|expirou|sem estoque", re.I)
# "R$ 100" para um produto de R$ 1.999 na loja é outro número do post (cupom, desconto), não o preço
PRECO_SUSPEITO = 0.15
HORAS_FRESCA = 3  # post dos canais mais velho que isso não é pego
# "De R$ 799 por R$ 496" vale 496
PRECO_RE = re.compile(r"(?:\bde\b\W*R\$\s*[\d.,]+\W*por\b\W*)?R\$\s*([\d.,]+)", re.I)
# "Cupom: CODIGO", na mesma linha ou na de baixo; "852 moedas" e "RESGATE O CUPOM" não são código
CUPOM_POST_RE = re.compile(r"(?i:cupom):\s*(?!RESGAT|\d+\b|[A-Z]+[ \t]+[A-Z])([A-Z0-9]{4,})\b")
# cupom sem código: a pessoa precisa clicar em "resgatar" para o preço valer
RESGATE_RE = re.compile(r"\bresgat\w+\s+(?:\w+\s+){0,3}cupo", re.I)
RESGATE = "resgate na loja antes de comprar"
# aviso de cupom da loja, não é produto
AVISO_CUPOM_RE = re.compile(r"(?:novos?\s+)?cupo(?:m|ns)\b", re.I)
SEM_TROCA = SUGERIR + ("aliexpress", "magazinevoce", "wa.me")  # não abre esses
SHOPEE_API = "https://open-api.affiliate.shopee.com.br/graphql"
# shopee.com.br/product/LOJA/ITEM, /opaanlp/LOJA/ITEM (link de afiliado aberto) ou /nome-i.LOJA.ITEM
SHOPEE_ITEM_RE = re.compile(r"(?:/(?:product|opaanlp)/|-i\.)(\d+)[/.](\d+)")
# páginas de cupom da Shopee: shopee.com.br/m/cupom-de-desconto, /user/voucher-wallet
SHOPEE_CUPOM_RE = re.compile(r"/m/[\w-]+/?|/user/voucher-wallet/?", re.A)
# código de cupom solto no texto: maiúsculas E números (não pega "SHOPEE" nem pedaço de link)
CODIGO_RE = re.compile(r"(?<![/\w])(?=[A-Z]*\d)(?=\d*[A-Z])[A-Z0-9]{5,}\b")
# linha de aviso de cupom que vale copiar; o resto é propaganda do canal de origem
REGRA_RE = re.compile(r"\d|v[áa]lid|somente|apenas|pagando", re.I)
ASIN_RE = re.compile(r"/(?:dp|gp/product)/([A-Z0-9]{10})")

AJUDA = (
    "Como usar:\n"
    "1) Oferta avulsa (uma por linha; pode mandar com foto):\n"
    "link | título | preço | cupom\n\n"
    "2) Catálogo (uma vez por produto; pode mandar com foto):\n"
    "/add link | título | marca | preço | preço de (opcional)\n"
    "Ex: /add https://meli.la/xxx | Kérastase Elixir 100ml | Kerastase | 269,90 | 289,90\n\n"
    "3) Cupons do dia: encaminhe a mensagem de cupons (🎟️ CODIGO 👉 R$20 OFF).\n"
    "O bot posta os cupons com as regras (sem os links) e aplica nos produtos do /add da mesma marca.\n\n"
    "4) Sugestões do Mercado Livre que o bot te manda: toque em Responder e cole o SEU link.\n"
    "Se o preço mudou, mande link e preço. Ex: https://meli.la/xxx 540\n\n"
    "Comandos: /fila, /catalogo, /ajuda"
)

# Títulos chamativos (escolhidos pelo título, para variar entre posts)
ABERTURAS = ("🔥", "🚨", "⚡", "💥")
DINHEIRO_RE = re.compile(r"^(R\$)?\s*[\d.,]+$")
# "de R$ 289,90 por R$ 249,90 com cupom (-14%)", gerado por aplicar_cupons
DE_POR_RE = re.compile(r"de (R\$ [\d.,]+) por (R\$ [\d.,]+).*?(\(-\d+%\))")
MAX_TITULO = 400  # letras; a legenda de foto do Telegram aceita 1024 no total
DIAS_SEM_REPETIR = 3  # o mesmo produto não volta ao canal antes disso

# "🎟️ CODIGO 👉 R$20 OFF" ou "15% OFF", com "Compra mín.: R$229" opcional logo depois
CUPOM_RE = re.compile(
    r"([A-Z0-9]{3,})\s*👉\s*(?:R\$\s*([\d.,]+)|(\d+)\s*%)\s*OFF"
    r"(?:\s*Compra\s+m[ií]n(?:ima|\.)?:?\s*R\$\s*([\d.,]+))?", re.I)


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
        dados, cabecalho = urllib.parse.urlencode(params).encode(), {}
        if any(isinstance(v, bytes) for v in params.values()):  # foto como arquivo: multipart
            limite = f"bot{time.time_ns()}"
            dados = b"".join(
                f'--{limite}\r\nContent-Disposition: form-data; name="{k}"'.encode()
                + (b'; filename="foto.jpg"\r\nContent-Type: image/jpeg\r\n\r\n' + v if isinstance(v, bytes)
                   else f"\r\n\r\n{v}".encode()) + b"\r\n"
                for k, v in params.items()) + f"--{limite}--\r\n".encode()
            cabecalho = {"Content-Type": f"multipart/form-data; boundary={limite}"}
        for _ in range(3):
            try:
                req = urllib.request.Request(self.base + metodo, data=dados, headers=cabecalho)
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
            except OSError:  # o pedido foi, mas a resposta não chegou
                if metodo.startswith("send"):  # pode já ter saído: repetir duplicaria o post
                    print(f"Telegram não confirmou {metodo}: considerado enviado")
                    return {}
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
    db.execute("CREATE TABLE IF NOT EXISTS sugestoes(origem TEXT PRIMARY KEY, titulo TEXT, preco TEXT,"
               " cupom TEXT, link TEXT, foto TEXT, criado TEXT, msg_id INTEGER)")
    db.execute(
        "CREATE TABLE IF NOT EXISTS catalogo(link TEXT PRIMARY KEY, titulo TEXT, marca TEXT,"
        "preco REAL, preco_de REAL, foto TEXT)")
    for col in ("foto", "expira", "fonte", "origem", "msg_id", "esgotado", "vendas"):  # colunas novas na fila que já existe no GitHub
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


def enfileirar_cupons(db, texto):
    """Mensagem de cupons -> um post só com código, desconto e regras (sem links nem a introdução)."""
    linhas, codigos = [], []
    for linha in map(str.strip, texto.splitlines()):
        if CUPOM_RE.search(linha):
            codigos.append(CUPOM_RE.search(linha)[1].upper())
            linhas += [""] * bool(linhas) + [linha]
        elif codigos and linha and "http" not in linha:
            linhas.append(linha)
    agora = datetime.now(FUSO)
    loja = ""
    if "shopee" in texto.lower():
        loja, linhas = "shopee:", ["Cupons Shopee"] + linhas
    cur = db.execute(  # o "link" só identifica: a mesma mensagem não entra duas vezes no dia
        "INSERT OR IGNORE INTO ofertas(link,titulo,preco,cupom,criado) VALUES(?,?,'','',?)",
        (f"cupons:{loja}{agora.date()}:{','.join(codigos)}", "\n".join(linhas), agora.isoformat(timespec="seconds")))
    db.commit()
    return f"✅ Post com {len(codigos)} cupom(ns) na fila do canal" if cur.rowcount \
        else "⚠️ Você já mandou esses cupons hoje"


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
    return (link, textwrap.shorten(titulo, MAX_TITULO, placeholder="…"), preco[:40], cupom[:40]), None


def formatar(titulo, preco, cupom, link):
    """Texto final da oferta (HTML do Telegram)."""
    if link.startswith("cupons:shopee:"):  # veio de cupom_shopee, ou de enfileirar_cupons (sem título)
        cabeca, _, resto = titulo.partition("\n")
        return f"🚨 <b>{html.escape(cabeca.upper())}</b>\n\n" + CODIGO_RE.sub(
            r"<code>\g<0></code>", html.escape(resto))  # toque copia
    if link.startswith("cupons:"):  # veio de enfileirar_cupons
        return "🚨 <b>CUPONS MERCADO LIVRE</b>\n\n" + re.sub(
            r"([A-Z0-9]{3,})(\s*👉)", r"<code>\1</code>\2", html.escape(titulo))  # toque copia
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
        linhas.append("🎟 Cupom: " + (cupom if cupom == RESGATE
                                      else "<code>" + html.escape(cupom) + "</code>"))  # toque copia
    linhas.append("🛒 " + html.escape(link))
    return "\n".join(linhas)


def baixar(url):
    """GET simples -> (url final depois dos redirecionamentos, html). Nunca levanta erro."""
    req = urllib.request.Request(url, headers={"User-Agent": "Mozilla/5.0"})
    try:
        with urllib.request.urlopen(req, timeout=10) as r:
            if "amazon." in r.geturl():  # da Amazon só precisamos do endereço final
                return r.geturl(), ""
            return r.geturl(), r.read(800_000).decode("utf-8", "replace")
    except urllib.error.HTTPError as e:
        return e.geturl(), ""  # ex.: Amazon bloqueia robô, mas a URL final já serve
    except (OSError, ValueError):
        return url, ""


def foto_envio(foto):
    """file_id do Telegram passa direto; foto dos canais (URL) o bot baixa e manda o arquivo,
    porque o Telegram não consegue baixar desses links sozinho."""
    if not foto or not foto.startswith("https://"):
        return foto
    try:
        req = urllib.request.Request(foto, headers={"User-Agent": "Mozilla/5.0"})
        with urllib.request.urlopen(req, timeout=15) as r:
            return r.read(5_000_000)
    except (OSError, ValueError):
        return None


def shopee_api(consulta):
    """Consulta a API de afiliados da Shopee -> dados, ou None se não há chave ou ela falhou."""
    app = os.environ.get("SHOPEE_APP_ID", "").strip()
    segredo = os.environ.get("SHOPEE_SECRET", "").strip()
    if not app or not segredo:
        return None
    corpo = json.dumps({"query": consulta})
    for _ in range(5):
        hora = int(time.time())
        assinatura = hashlib.sha256(f"{app}{hora}{corpo}{segredo}".encode()).hexdigest()
        req = urllib.request.Request(SHOPEE_API, data=corpo.encode(), headers={
            "Content-Type": "application/json",
            "Authorization": f"SHA256 Credential={app}, Timestamp={hora}, Signature={assinatura}"})
        try:
            with urllib.request.urlopen(req, timeout=15) as r:
                resposta = json.load(r)
            if not resposta.get("errors"):
                return resposta["data"]
            erro = resposta["errors"][0].get("message") or ""
        except (OSError, ValueError, KeyError, TypeError) as e:
            print(f"Shopee não respondeu direito: {type(e).__name__}")
            return None
        if "[10000]" not in erro:  # 10000 = falha ao acaso do lado deles: tentar de novo resolve
            break
    print(f"Shopee recusou: {erro}")
    return None


def vendas_shopee(db, link):
    """(quantas vendas, preço na loja) do produto do NOSSO link; (None, None) se não der pra saber."""
    produto = db.execute("SELECT chave FROM meta WHERE valor=? AND chave LIKE 'https://shopee.com.br/product/%'",
                         (link,)).fetchone()
    if not produto:
        return None, None
    loja, item = produto[0].split("/")[-2:]
    dados = shopee_api("{productOfferV2(shopId:%s,itemId:%s,limit:1){nodes{sales priceMin}}}" % (loja, item))
    achados = ((dados or {}).get("productOfferV2") or {}).get("nodes")
    return (achados[0]["sales"], float(achados[0]["priceMin"] or 0)) if achados else (None, None)


def link_shopee(db, link, cupom=False):
    """Link da Shopee de outro grupo -> a mesma página com o NOSSO link, pela API de afiliados.
    None se não há chave, não é página de produto (ou de cupom, se cupom=True) ou a API falhou."""
    if not os.environ.get("SHOPEE_APP_ID", "").strip():
        return None  # sem chave: nem abre o link
    final = urllib.parse.urlparse(baixar(link)[0])
    item = SHOPEE_ITEM_RE.search(final.path)
    if final.hostname not in ("shopee.com.br", "www.shopee.com.br"):
        return None
    if item:
        produto = f"https://shopee.com.br/product/{item[1]}/{item[2]}"
    elif cupom and SHOPEE_CUPOM_RE.fullmatch(final.path):
        produto = f"https://shopee.com.br{final.path}"
    else:
        return None
    # guarda o link gerado: a fila reconhece produto repetido pelo link, e a API pode gerar outro
    nosso = _meta(db, produto)
    if nosso:
        return nosso
    dados = shopee_api('mutation{generateShortLink(input:{originUrl:"%s"}){shortLink}}' % produto)
    nosso = ((dados or {}).get("generateShortLink") or {}).get("shortLink")
    if not nosso:
        return None
    db.execute("INSERT OR REPLACE INTO meta(chave,valor) VALUES(?,?)", (produto, nosso))
    return nosso


def trocar_link(db, link):
    """Link de afiliado de outro grupo -> o mesmo produto com o NOSSO código (ou None)."""
    host = urllib.parse.urlparse(link).hostname or ""
    if host == "shope.ee" or host.endswith("shopee.com.br"):
        return link_shopee(db, link)
    if not host or host == "t.me" or any(x in host for x in SEM_TROCA):
        return None
    # link direto da Amazon nem precisa abrir
    final = link if host.endswith("amazon.com.br") else baixar(link)[0]
    host = urllib.parse.urlparse(final).hostname or ""
    asin = ASIN_RE.search(final)
    if host.endswith("amazon.com.br") and asin:
        return f"https://www.amazon.com.br/dp/{asin[1]}?tag={AMAZON_TAG}"
    return None


def ler_cupom(texto):
    """Código do cupom citado no post, RESGATE se for cupom sem código, ou ''."""
    codigo = CUPOM_POST_RE.search(texto)
    return codigo[1] if codigo else RESGATE if RESGATE_RE.search(texto) else ""


def ler_canal(canal):
    """Últimos ~20 posts de um canal público (página t.me/s/canal): [(id, quando, texto, links, foto)]."""
    _, pagina = baixar(f"https://t.me/s/{canal}")
    posts = []
    for bloco in pagina.split('data-post="')[1:]:
        pid = re.match(r"[^/\"]+/(\d+)", bloco)
        quando = re.search(r'<time datetime="([^"]+)"', bloco)
        corpo = re.search(r"js-message_text[^>]*>(.*?)</div>", bloco, re.S)
        if not (pid and quando and corpo):
            continue
        links = [html.unescape(l) for l in re.findall(r'href="(https://[^"]+)"', corpo[1])]
        texto = html.unescape(re.sub(r"<[^>]+>", "", re.sub(r"<br\s*/?>", "\n", corpo[1])))
        foto = re.search(r"message_photo_wrap[^>]*background-image:url\('(https://[^']+)'\)", bloco)
        posts.append((int(pid[1]), datetime.fromisoformat(quando[1]), texto, links,
                      foto[1] if foto else None))
    return posts


def reler(origem, preco, cupom):
    """(preço, cupom) que estão agora no post de origem; se não der pra ler, os que já tínhamos."""
    canal, pid = origem.split("/")
    for p, _, texto, *_ in ler_canal(f"{canal}?before={int(pid) + 1}"):
        atual = PRECO_RE.search(texto) if p == int(pid) else None
        if atual and valor(atual[1]):
            return reais(valor(atual[1])), ler_cupom(texto)
    return preco, cupom


def cupom_acabou(db, cupom):
    """Algum canal avisou hoje que esse código acabou? (o preço com ele não vale mais)"""
    return cupom not in ("", RESGATE) and db.execute(
        "SELECT 1 FROM ofertas WHERE cupom=? AND esgotado IS NOT NULL AND expira=?",
        (cupom, datetime.now(FUSO).date().isoformat())).fetchone() is not None


def cupom_shopee(db, texto, canal, origem, agora):
    """Aviso de cupom da Shopee de um canal -> post na fila com as regras e o NOSSO link (1 = entrou)."""
    texto = re.split(r"[(#]\s*an[úu]ncio", texto, flags=re.I)[0]
    linhas, regras = [], ""
    for linha in filter(None, map(str.strip, texto.splitlines())):
        sem_link = re.sub(r"https?://\S+", "", linha).strip()
        if not linhas or REGRA_RE.search(sem_link):  # a 1ª linha é o título ("Novo Cupom Shopee Full")
            linhas.append(sem_link)
            regras += sem_link + "\n"
        for link in re.findall(r"https?://\S+", linha):
            host = urllib.parse.urlparse(link).hostname or ""
            nosso = link_shopee(db, link, cupom=True) if host.endswith(("shopee.com.br", "shope.ee")) else None
            if not nosso:
                return 0  # nunca posta link dos outros
            linhas.append("👉 " + nosso)
    codigos = sorted(set(CODIGO_RE.findall(regras)))
    # o mesmo cupom em vários canais entra uma vez por dia: reconhece pelo código, ou pelos valores
    chave = codigos or re.findall(r"\d+", regras)
    if not chave or not any(l.startswith("👉 https") for l in linhas):
        return 0
    linhas[0] = re.sub(r"^\W+", "", linhas[0])
    hoje = agora.date().isoformat()
    return db.execute(
        "INSERT OR IGNORE INTO ofertas(link,titulo,preco,cupom,criado,expira,fonte,origem) VALUES(?,?,'',?,?,?,?,?)",
        (f"cupons:shopee:{hoje}:{','.join(chave)}", "\n".join(linhas), codigos[0] if len(codigos) == 1 else "",
         agora.isoformat(timespec="seconds"), hoje, canal, origem)).rowcount


def mais_vendidos(db, agora=None):
    """Completa a fila da Shopee com campeões de venda de lojas oficiais, para quando os canais não bastam."""
    agora = agora or datetime.now(FUSO)
    hoje, novas = agora.date().isoformat(), 0
    if db.execute("SELECT COUNT(*) FROM ofertas WHERE fonte=? AND postado IS NULL AND expira=?",
                  (MAIS_VENDIDOS, hoje)).fetchone()[0] >= 4:
        return 0
    buscas = random.sample(BUSCAS_TECH, 3) + random.sample(BUSCAS_VIDA, 1)
    random.shuffle(buscas)
    for busca in buscas:
        dados = shopee_api('{productOfferV2(keyword:"%s",sortType:2,limit:50){nodes{shopId itemId productName sales'
                           ' priceMin priceMax priceDiscountRate ratingStar shopType imageUrl offerLink}}}' % busca)
        achados = [n for n in ((dados or {}).get("productOfferV2") or {}).get("nodes") or []
                   if 1 in (n["shopType"] or []) and n["sales"] >= 50  # 1 = loja oficial
                   and float(n["ratingStar"] or 0) >= 4.7 and n["priceDiscountRate"] >= 10 and n["offerLink"]]
        for n in sorted(achados, key=lambda n: -n["sales"]):
            produto = f"https://shopee.com.br/product/{n['shopId']}/{n['itemId']}"
            link, preco = _meta(db, produto) or n["offerLink"], reais(float(n["priceMin"]))
            if n["priceMax"] != n["priceMin"]:
                preco = "a partir de " + preco
            cur = db.execute(
                "INSERT OR IGNORE INTO ofertas(link,titulo,preco,cupom,criado,foto,expira,fonte) VALUES(?,?,?,'',?,?,?,?)",
                (link, textwrap.shorten(n["productName"], MAX_TITULO, placeholder="…"), preco,
                 agora.isoformat(timespec="seconds"), n["imageUrl"], hoje, MAIS_VENDIDOS))
            if cur.rowcount:  # um por busca, para variar; o que já saiu não repete
                db.execute("INSERT OR REPLACE INTO meta(chave,valor) VALUES(?,?)", (produto, link))
                novas += 1
                break
    db.commit()
    print(f"Mais vendidos da Shopee: {novas} na fila")
    return novas


def titulo_produto(texto):
    """Nome do produto nos canais que abrem com uma frase de efeito: a última linha antes do preço."""
    antes = [l.strip() for l in texto[:texto.find("R$")].splitlines()[:-1] if l.strip()]
    return antes[-1] if antes else ""


def buscar_fontes(tg, db, grupo_id, agora=None):
    """Lê os canais FONTES: Amazon e Shopee (com a API) vão pra fila com o nosso link, ML vira sugestão,
    e post marcado como esgotado (ou cupom que acabou) é marcado no nosso canal também."""
    agora = agora or datetime.now(FUSO)
    limite = (agora - timedelta(days=DIAS_SEM_REPETIR)).isoformat(timespec="seconds")
    novas = 0
    for canal in FONTES + FONTES_AMAZON:
        ultimo = int(_meta(db, "ult_" + canal, 0))
        posts = ler_canal(canal)
        for pid, quando, texto, links, foto in posts:
            origem = f"{canal}/{pid}"
            if ESGOTOU_RE.search(texto):  # vale também para post antigo que eles editaram
                marcar_esgotado(tg, db, grupo_id, origem, texto)
                continue
            if pid <= ultimo or agora - quando > timedelta(hours=HORAS_FRESCA):
                continue
            titulo = next((l for l in texto.splitlines() if l.strip()), "")
            if canal in FONTES_AMAZON:
                titulo = titulo_produto(texto)
                links = [l for l in links if re.search("amazon|amzn", urllib.parse.urlparse(l).hostname or "")]
                if not links or CONDICAO_RE.search(texto) or not (TECH_RE.search(titulo) or VIDA_RE.search(titulo)):
                    continue
            titulo = re.sub(r"^\W+", "", titulo)
            titulo = textwrap.shorten(titulo, MAX_TITULO, placeholder="…")  # sem cortar palavra
            if AVISO_CUPOM_RE.match(titulo):
                novas += cupom_shopee(db, texto, canal, origem, agora)
                continue
            preco = PRECO_RE.search(texto)
            if not (preco and valor(preco[1])):
                continue  # aviso, propaganda do grupo...
            dados = (titulo, reais(valor(preco[1])), ler_cupom(texto))
            link = next(filter(None, (trocar_link(db, l) for l in links)), None)  # 1º link que deu pra trocar
            if link:
                vendas, na_loja = vendas_shopee(db, link)
                if na_loja and valor(preco[1]) < na_loja * PRECO_SUSPEITO:
                    print(f"Preço lido errado, ignorado: {origem}")
                    continue
                if "amazon" in link:  # a Amazon não informa vendas: só põe tecnologia na frente
                    vendas = 1 if TECH_RE.search(titulo) else 0
                # mesmo produto em vários canais = mesmo link: entra uma vez só
                cur = db.execute(
                    "INSERT INTO ofertas(link,titulo,preco,cupom,criado,foto,expira,fonte,origem,vendas)"
                    " VALUES(?,?,?,?,?,?,?,?,?,?) ON CONFLICT(link) DO UPDATE SET titulo=excluded.titulo,"
                    " preco=excluded.preco, cupom=excluded.cupom, criado=excluded.criado,"
                    " foto=excluded.foto, expira=excluded.expira, fonte=excluded.fonte,"
                    " origem=excluded.origem, vendas=excluded.vendas, postado=NULL, msg_id=NULL, esgotado=NULL "
                    # já na fila: fica como está; postado há +3 dias, ou venceu sem ser postado: volta
                    "WHERE ofertas.postado < ? OR (ofertas.postado IS NULL AND ofertas.expira < ?)",
                    (link, *dados, agora.isoformat(timespec="seconds"), foto,
                     agora.date().isoformat(), canal, origem, vendas, limite, agora.date().isoformat()))
                novas += cur.rowcount
            elif any(x in (urllib.parse.urlparse(l).hostname or "") for l in links for x in SUGERIR):
                deles = next(l for l in links if any(x in l for x in SUGERIR))
                hoje = agora.date().isoformat()
                db.execute(  # mesmo título hoje (veio de outro canal) = mesma sugestão
                    "INSERT OR IGNORE INTO sugestoes(origem,titulo,preco,cupom,link,foto,criado)"
                    " SELECT ?,?,?,?,?,?,? WHERE NOT EXISTS"
                    " (SELECT 1 FROM sugestoes WHERE lower(titulo)=lower(?) AND criado=?)",
                    (origem, *dados, deles, foto, hoje, titulo, hoje))
        if posts:
            db.execute("INSERT OR REPLACE INTO meta(chave,valor) VALUES(?,?)",
                       ("ult_" + canal, str(max(ultimo, max(p[0] for p in posts)))))
        db.commit()
    print(f"Dos canais: {novas} oferta(s) nova(s) na fila")
    return novas


def marcar_esgotado(tg, db, grupo_id, origem, texto):
    """Nossa oferta que veio deste post, ou com um cupom citado nele: tira da fila e,
    se já foi postada, edita o post no canal com 🚫 ESGOTADO."""
    codigos = set(re.findall(r"\b[A-Z0-9]{4,}\b", texto))
    for oid, titulo, preco, cupom, link, msg_id in db.execute(
            "SELECT id,titulo,preco,cupom,link,msg_id FROM ofertas WHERE esgotado IS NULL"
            " AND (origem=? OR (cupom<>'' AND cupom IN (SELECT value FROM json_each(?))))",
            (origem, json.dumps(sorted(codigos)))).fetchall():
        if msg_id:
            aviso = "🚫 <b>ESGOTADO</b>\n\n" + formatar(titulo, preco, cupom, link)
            try:
                tg.chamar("editMessageCaption", chat_id=grupo_id, message_id=msg_id,
                          caption=aviso, parse_mode="HTML")
            except RuntimeError:  # post sem foto é texto
                try:
                    tg.chamar("editMessageText", chat_id=grupo_id, message_id=msg_id,
                              text=aviso, parse_mode="HTML")
                except RuntimeError as e:
                    print(f"Não consegui marcar esgotado: {e}")
        db.execute("UPDATE ofertas SET esgotado=1 WHERE id=?", (oid,))
    db.execute("UPDATE sugestoes SET msg_id=0 WHERE msg_id IS NULL AND"  # 0 = não sugerir mais
               " (origem=? OR (cupom<>'' AND cupom IN (SELECT value FROM json_each(?))))",
               (origem, json.dumps(sorted(codigos))))
    db.commit()


def enviar_sugestoes(tg, db, dono_id, agora=None):
    """Manda pro seu privado as ofertas de hoje do Mercado Livre (com cupom antes)."""
    agora = agora or datetime.now(FUSO)
    pendentes = db.execute(
        "SELECT origem,titulo,preco,cupom,link,foto FROM sugestoes WHERE msg_id IS NULL AND criado=?"
        " AND link NOT LIKE '%shope%' ORDER BY cupom='', rowid DESC LIMIT ?", (agora.date().isoformat(), MAX_SUGESTOES)).fetchall()
    with ThreadPoolExecutor(5) as ex:  # a sugestão pode ter horas: mostra o preço de agora
        atuais = list(ex.map(lambda s: reler(s[0], s[2], s[3]), pendentes))
    enviadas = 0
    for (origem, titulo, _, _, link, foto), (preco, cupom) in zip(pendentes, atuais):
        if cupom_acabou(db, cupom):
            db.execute("UPDATE sugestoes SET msg_id=0 WHERE origem=?", (origem,))
            db.commit()
            continue
        texto = (f"💡 <b>{html.escape(titulo)}</b>\n💵 {preco}\n"
                 + (f"🎟 Cupom: <code>{html.escape(cupom)}</code>\n" if cupom else "")
                 + f"🔗 {html.escape(link)}\n\n↩️ <i>Responda esta mensagem com o SEU link</i>")
        try:
            arquivo = foto_envio(foto)
            if not arquivo:
                raise RuntimeError("sem foto")
            r = tg.chamar("sendPhoto", chat_id=dono_id, photo=arquivo, caption=texto, parse_mode="HTML")
        except RuntimeError:
            r = tg.chamar("sendMessage", chat_id=dono_id, text=texto, parse_mode="HTML")
        db.execute("UPDATE sugestoes SET msg_id=? WHERE origem=?", (r.get("message_id", 0), origem))
        db.commit()
        enviadas += 1
    return enviadas


def aceitar_sugestao(db, respondida, texto):
    """Você respondeu uma sugestão (💡) com o seu link: entra na fila.
    Os dados vêm da própria mensagem respondida (preço e cupom são relidos no canal de origem). None se não era resposta a uma sugestão."""
    corpo = respondida.get("caption") or respondida.get("text") or ""
    titulo = re.search(r"💡\s*(.+)", corpo)
    if not titulo:
        return None
    preco = re.search(r"💵\s*(.+)", corpo)
    cupom = re.search(r"Cupom:\s*(.+)", corpo)
    foto = respondida["photo"][-1]["file_id"] if respondida.get("photo") else None
    origem = db.execute("SELECT origem FROM sugestoes WHERE msg_id=?",
                        (respondida.get("message_id"),)).fetchone()  # para o aviso de esgotado
    link = re.search(r"https://\S+", texto)
    dados, erro = interpretar(f"{link[0] if link else texto} | {titulo[1]}")
    if erro:
        return f"❌ {erro}"
    agora = datetime.now(FUSO)
    preco, cupom = preco[1].strip() if preco else "", cupom[1].strip() if cupom else ""
    seu_preco = re.search(r"\d[\d.,]*", texto.replace(link[0], ""))  # "link 540": você conferiu na loja
    if seu_preco and valor(seu_preco[0]):
        preco, cupom = reais(valor(seu_preco[0])), ""
    else:
        if origem:  # a sugestão pode ter horas: vale o que está no post de origem agora
            preco, cupom = reler(origem[0], preco, cupom)
        if cupom_acabou(db, cupom):
            return (f"🚫 Não pus na fila: o cupom {cupom} acabou, então {preco} não vale mais.\n\n"
                    "Veja o preço de agora na loja e responda a sugestão de novo com link e preço. Ex:\n"
                    f"{link[0]} 540")
    cur = db.execute(
        "INSERT OR IGNORE INTO ofertas(link,titulo,preco,cupom,criado,foto,expira,origem)"
        " VALUES(?,?,?,?,?,?,?,?)",  # sem "fonte": é sua, sai antes das automáticas
        (dados[0], dados[1], preco, cupom, agora.isoformat(timespec="seconds"), foto,
         agora.date().isoformat(), origem[0] if origem else None))
    db.commit()
    return f"✅ Na fila: {dados[1][:50]} | {preco}" + (f" | cupom {cupom}" if cupom else "") \
        if cur.rowcount else "⚠️ Esse link já estava na fila/postado"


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
        respondida = m.get("reply_to_message")
        aceita = aceitar_sugestao(db, respondida, texto) if respondida else None
        if aceita:
            resposta = aceita
        elif texto.startswith(("/start", "/ajuda")):
            resposta = AJUDA
        elif texto.startswith("/fila"):
            n = db.execute("SELECT COUNT(*) FROM ofertas WHERE postado IS NULL AND esgotado IS NULL AND"
                           " (expira IS NULL OR expira >= ?)",
                           (datetime.now(FUSO).date().isoformat(),)).fetchone()[0]
            resposta = f"Na fila: {n} oferta(s)."
        elif texto.startswith("/catalogo"):
            itens = db.execute("SELECT marca,titulo,preco FROM catalogo ORDER BY marca").fetchall()
            resposta = "📚 Catálogo (/add):\n" + (
                "\n".join(f"• {m_} | {t[:40]} | {reais(p)}" for m_, t, p in itens) or "vazio")
            suas = db.execute(  # links avulsos e respostas às sugestões, mais novos antes
                "SELECT CASE WHEN esgotado IS NOT NULL THEN '🚫 esgotada' WHEN postado IS NOT NULL THEN '✅ postada'"
                " WHEN expira < ? THEN '⌛ venceu' ELSE '⏳ na fila' END, titulo, preco"
                " FROM ofertas WHERE fonte IS NULL ORDER BY id DESC LIMIT 15",
                (datetime.now(FUSO).date().isoformat(),)).fetchall()
            resposta += "\n\n📨 Últimas que você mandou:\n" + (
                "\n".join(f"{s} | {t.splitlines()[0][:40]} | {p}" for s, t, p in suas) or "nenhuma")
        elif texto.startswith("/add"):
            resposta = adicionar_catalogo(db, texto[4:], foto)
        elif CUPOM_RE.search(texto):
            resposta, produtos = enfileirar_cupons(db, texto), aplicar_cupons(db, texto)
            if "✅" in produtos or "⏸️" in produtos:  # nenhum produto do /add combinou: nem menciona
                resposta += "\n\nProdutos do /add:\n" + produtos
        elif re.fullmatch(r"https://\S+", texto):  # só um link: faltou dizer de qual produto é
            resposta = ("Recebi só o link, então não sei de qual produto é. 🙂\n\n"
                        "Se for de uma sugestão 💡: arraste a sugestão pra esquerda (ou segure e toque "
                        "em Responder) e cole o link ali.\n\n"
                        "Se for uma oferta sua: link | título | preço | cupom")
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
    """Posta até max_posts ofertas, revezando Shopee, Amazon e o resto (ML e cupons); se falta uma loja, as outras completam.
    Só nas horas escolhidas e com intervalo mínimo entre as levas (minutos)."""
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
        "SELECT id,titulo,preco,cupom,link,foto FROM (SELECT *, ROW_NUMBER() OVER (PARTITION BY loja"
        # suas ofertas primeiro (na ordem em que mandou); depois as dos canais: as das últimas horas antes
        # (preço velho engana), entre elas as mais vendidas (só a Shopee informa), e por fim as mais novas
        " ORDER BY fonte IS NOT NULL, CASE WHEN fonte IS NULL THEN id END, criado < ?, fonte=?,"
        " CAST(COALESCE(vendas, 0) AS INTEGER) DESC, id DESC) AS vez FROM (SELECT *,"
        " CASE WHEN link LIKE 'https://%shope%' THEN 1 WHEN link LIKE '%amazon.%' OR link LIKE '%amzn.%' THEN 2 ELSE 3 END"
        " AS loja FROM ofertas WHERE postado IS NULL AND esgotado IS NULL AND (expira IS NULL OR expira >= ?)))"
        " ORDER BY vez, loja LIMIT ?",
        ((agora - timedelta(hours=HORAS_FRESCA)).isoformat(timespec="seconds"), MAIS_VENDIDOS,
         agora.date().isoformat(), max_posts)).fetchall()
    for i, (oid, titulo, preco, cupom, link, foto) in enumerate(pendentes):
        if i:
            time.sleep(pausa)  # respeita o limite do Telegram
        texto = formatar(titulo, preco, cupom, link)
        try:
            arquivo = foto_envio(foto)
            if not arquivo:
                raise RuntimeError("sem foto")
            r = tg.chamar("sendPhoto", chat_id=grupo_id, photo=arquivo, caption=texto, parse_mode="HTML")
        except RuntimeError:  # sem foto, ou foto dos canais que o Telegram não conseguiu baixar
            r = tg.chamar("sendMessage", chat_id=grupo_id, parse_mode="HTML", text=texto)
        # msg_id: para editar com "ESGOTADO" depois
        db.execute("UPDATE ofertas SET postado=?, msg_id=? WHERE id=?",
                   (agora.isoformat(timespec="seconds"), r.get("message_id"), oid))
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
    max_posts = int(os.environ.get("MAX_POR_RODADA", 4))
    # 1 leva (4 posts) a cada 10 min, mesmo com rodadas de 2 em 2 min;
    # 9 dá folga porque a rodada varia alguns segundos
    intervalo = int(os.environ.get("INTERVALO_MIN", 9))
    horas = {int(h) for h in os.environ.get("HORARIOS", "7,8,9,10,11,12,13,14,15,16,17,18,19,20,21,22").split(",")}
    db = abrir_db()
    processar_mensagens(tg, db, dono)
    buscar_fontes(tg, db, grupo)
    agora = datetime.now(FUSO)
    # sugestões 1h antes de cada horário de postagem, uma leva por horário
    leva = f"sug_{agora:%Y-%m-%d_%H}"
    if agora.hour + 1 in horas and not _meta(db, leva):
        enviar_sugestoes(tg, db, dono, agora)
        db.execute("INSERT OR REPLACE INTO meta(chave,valor) VALUES(?,'1')", (leva,))
        db.commit()
    if agora.hour in horas:
        mais_vendidos(db, agora)
    postar(tg, db, grupo, max_posts, horas, intervalo=intervalo)


if __name__ == "__main__":
    try:
        main()
    except RuntimeError as e:
        sys.exit(f"Erro: {e}")
