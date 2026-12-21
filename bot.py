"""Bot de promoções para Telegram.

Roda UMA vez e sai (ideal para GitHub Actions a cada 15 min):
  1) lê as mensagens que você mandou no privado do bot e coloca as ofertas na fila;
  2) posta algumas ofertas da fila no grupo.

Só usa a biblioteca padrão do Python (nada para instalar).
"""
import html
import json
import os
import sqlite3
import sys
import time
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
    "Mande uma oferta por linha neste formato:\n"
    "link | título | preço | cupom\n"
    "(preço e cupom são opcionais)\n\n"
    "Exemplo:\n"
    "https://s.shopee.com.br/xxxx | SSD 1TB NVMe | R$ 289,90 | PROMO10\n\n"
    "Comandos: /fila (ver quantas faltam postar), /ajuda"
)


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
    db.commit()
    return db


def interpretar(linha):
    """'link | título | preço | cupom' -> (dados, None) ou (None, erro)."""
    partes = [p.strip() for p in linha.split("|")]
    if len(partes) < 2 or not partes[1]:
        return None, "faltou o título (formato: link | título | preço | cupom)"
    link, titulo = partes[0], partes[1]
    preco = partes[2] if len(partes) > 2 else ""
    cupom = partes[3] if len(partes) > 3 else ""
    host = urllib.parse.urlparse(link).hostname or ""
    if not link.startswith("https://") or not any(
        host == h or host.endswith("." + h) for h in HOSTS_OK
    ):
        return None, "link inválido ou de loja não permitida"
    return (link, titulo[:150], preco[:40], cupom[:40]), None


def formatar(titulo, preco, cupom, link):
    """Texto final da oferta (HTML do Telegram)."""
    linhas = ["🔥 <b>" + html.escape(titulo) + "</b>", ""]
    if preco:
        linhas.append("💰 " + html.escape(preco))
    if cupom:
        linhas.append("🎟️ Cupom: <code>" + html.escape(cupom) + "</code>")
    linhas += ["", "🛒 " + html.escape(link), "",
               "<i>Preço e estoque podem mudar. Link de afiliado.</i>"]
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
        texto = (m.get("text") or "").strip()
        if not texto:
            continue
        if texto.startswith(("/start", "/ajuda")):
            resposta = AJUDA
        elif texto.startswith("/fila"):
            n = db.execute("SELECT COUNT(*) FROM ofertas WHERE postado IS NULL").fetchone()[0]
            resposta = f"Na fila: {n} oferta(s)."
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
                    "INSERT OR IGNORE INTO ofertas(link,titulo,preco,cupom,criado) VALUES(?,?,?,?,?)",
                    (*dados, agora))
                if cur.rowcount:
                    ok += 1
                else:
                    avisos.append(f"⚠️ {dados[1][:40]}… já estava na fila/postada")
            db.commit()
            resposta = f"✅ {ok} oferta(s) na fila." + ("\n" + "\n".join(avisos) if avisos else "")
        tg.chamar("sendMessage", chat_id=dono_id, text=resposta)
    if novo_offset != offset:
        db.execute("INSERT OR REPLACE INTO meta(chave,valor) VALUES('offset',?)", (str(novo_offset),))
        db.commit()


def postar(tg, db, grupo_id, max_posts, hora_ini, hora_fim, agora=None, pausa=3):
    """Posta até max_posts ofertas da fila, só dentro do horário permitido."""
    agora = agora or datetime.now(FUSO)
    if not (hora_ini <= agora.hour < hora_fim):
        print(f"Fora do horário de postagem ({agora.hour}h).")
        return 0
    pendentes = db.execute(
        "SELECT id,titulo,preco,cupom,link FROM ofertas WHERE postado IS NULL ORDER BY id LIMIT ?",
        (max_posts,)).fetchall()
    for i, (oid, titulo, preco, cupom, link) in enumerate(pendentes):
        if i:
            time.sleep(pausa)  # respeita o limite do Telegram
        tg.chamar("sendMessage", chat_id=grupo_id, parse_mode="HTML",
                  text=formatar(titulo, preco, cupom, link))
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
    max_posts = int(os.environ.get("MAX_POR_RODADA", 2))
    hora_ini = int(os.environ.get("HORA_INICIO", 8))
    hora_fim = int(os.environ.get("HORA_FIM", 23))
    db = abrir_db()
    processar_mensagens(tg, db, dono)
    postar(tg, db, grupo, max_posts, hora_ini, hora_fim)


if __name__ == "__main__":
    try:
        main()
    except RuntimeError as e:
        sys.exit(f"Erro: {e}")
