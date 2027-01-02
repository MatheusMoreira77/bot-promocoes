# Bot de promoções (Telegram) — passo a passo no Windows

## 0. Segurança do token
O token é a senha do bot. Se ele apareceu em algum chat, no @BotFather mande `/revoke`,
escolha o bot e use o token NOVO. Nunca envie o arquivo `.env` para o GitHub.

## 1. Conferir o Python (PowerShell)
```powershell
python --version
```
Se aparecer "Python 3.x", está ok. Se der erro, me avise antes de instalar qualquer coisa.

## 2. Configurar no seu PC
1. Extraia a pasta `bot-promocoes` (por exemplo em `C:\bot-promocoes`).
2. Abra o PowerShell dentro dela:
```powershell
cd C:\bot-promocoes
copy .env.example .env
notepad .env
```
3. Em `.env`, cole só o `BOT_TOKEN` (o NOVO) e salve. Deixe DONO_ID e GRUPO_ID vazios por enquanto.

## 3. Descobrir seus IDs
1. No Telegram, mande "oi" para o seu bot **no privado** e escreva qualquer coisa **no grupo**.
2. Rode:
```powershell
python bot.py --descobrir
```
3. Vai listar linhas como `chat_id=-100123...  tipo=supergroup` (esse é o **GRUPO_ID**)
   e `chat_id=987...  tipo=private` (esse número é o seu **DONO_ID**).
4. Coloque os dois no `.env` (GRUPO_ID costuma ser negativo, mantenha o sinal de menos).

## 4. Testar no PC
```powershell
python -m unittest        # testes automáticos (usam um Telegram falso)
```
Teste de verdade: no privado do bot, mande
```
https://s.shopee.com.br/SEULINK | Fone Bluetooth XYZ | R$ 59,90 | PROMO10
```
e rode `python bot.py`. O bot responde "✅ 1 oferta na fila" e posta no grupo.
(Ele só posta nas horas de HORARIOS; para testar agora, coloque a hora atual em HORARIOS no `.env`.)

## 5. Deixar rodando 24/7 de graça (GitHub Actions)
1. Crie uma conta em github.com e um repositório **público** chamado `bot-promocoes`.
   (Público é o que deixa o Actions grátis e ilimitado. Por isso o token NUNCA vai no código.)
2. Envie para o repositório **somente** estes itens (Add file → Upload files):
   `bot.py`, `test_bot.py`, `.gitignore`, `.env.example` e a pasta `.github`.
   **Não envie o `.env`.**
   Dica: se o upload da pasta `.github` falhar, use Add file → Create new file, digite
   `.github/workflows/bot.yml` no nome e cole o conteúdo do arquivo.
3. No repositório: Settings → Secrets and variables → Actions → New repository secret.
   Crie 3 secrets: `BOT_TOKEN`, `DONO_ID`, `GRUPO_ID` (mesmos valores do `.env`).
4. Aba **Actions** → "bot-promocoes" → **Run workflow** para rodar a primeira vez.
5. Depois disso ele roda sozinho a cada ~10 min. A fila fica salva na branch `data`.

## Como usar no dia a dia
Mande ofertas ao bot no privado (do celular), uma por linha:
`link | título | preço | cupom` (preço e cupom opcionais).
Pode mandar com foto (a oferta vai na legenda).

**Catálogo + cupons do dia (Mercado Livre):**
- Uma vez por produto (pode ser com foto): `/add link | título | marca | preço | preço de`
- Todo dia: encaminhe ao bot a mensagem de cupons (`🎟️ CODIGO 👉 R$20 OFF` / `Compra mín.: R$229`).
  O bot põe na fila um post só com os cupons e as regras (sem os links).
  Ele também liga cada cupom aos produtos cuja marca aparece no código, calcula o preço e põe na fila.
  Cupom vale só no dia; o mesmo produto não volta antes de 3 dias.
- Preço mudou? Mande o `/add` do produto de novo com o preço novo.

Comandos: `/fila` (quantas faltam sair), `/catalogo` (produtos do `/add` e a situação das últimas 15 que você mandou) e `/ajuda`.

**Ofertas automáticas dos canais:** a cada rodada o bot lê os canais públicos da lista `FONTES`
(no começo do `bot.py`) e pega as ofertas das últimas 3h:
- **Amazon:** troca o link pelo seu código (`AMAZON_TAG`) e põe na fila sozinho.
- **Shopee:** com a API de afiliados (`SHOPEE_APP_ID` e `SHOPEE_SECRET` no `.env` e nos Secrets do GitHub),
  troca pelo seu link e põe na fila sozinho. Entre as ofertas das últimas 3h, saem antes as mais vendidas na Shopee. Sem a API, ou se ela falhar, a oferta é ignorada.
- **Canais só da Amazon (`FONTES_AMAZON`):** entram só tecnologia, eletro, treino e autocuidado (listas `TECH_RE` e `VIDA_RE`).
  Preço que só vale com assinatura ou levando várias unidades é ignorado.
- **Mais vendidos da Shopee:** quando os canais não bastam, o bot busca campeões de venda em lojas oficiais (`BUSCAS_TECH` e `BUSCAS_VIDA`).
- **Cupons da Shopee:** aviso de cupom nos canais vira post com o código, as regras e o seu link.
- **Mercado Livre:** de hora em hora (6h às 21h) o bot te manda até 10 sugestões
  no privado (com cupom antes). Toque em **Responder** na sugestão e cole o SEU link: entra na fila.
  Se o preço na loja for outro, responda com link e preço (`https://meli.la/xxx 540`).
- **Esgotado:** se o canal de origem marcar o post como esgotado, ou avisar que o cupom acabou,
  o bot edita o seu post com 🚫 ESGOTADO e tira da fila o que ainda não saiu.

A cada 10 min, das 7h às 22h59, saem 4 promos, revezando Shopee e Amazon (o Mercado Livre e os cupons
entram no rodízio). Se faltar oferta de uma loja, as outras completam.
As ofertas que você manda (e as sugestões que você aceita) saem antes das automáticas.

## Limitações para saber
- O GitHub pode atrasar a rodada de 10 min em alguns minutos, então as respostas do bot não são instantâneas.
- Se o repositório ficar muito tempo parado, o GitHub pode pausar o agendamento.
  Se isso acontecer, é só reativar na aba Actions.
- A parte da nuvem (GitHub Actions) eu não consegui testar daqui. Se a primeira execução der erro,
  me mande o texto do erro da aba Actions (sem tokens) que eu corrijo.
