"""
Resposta automática ao ATC do próprio simulador (MSFS 2024).

O SimConnect não informa o texto do ATC. Mas cada janela da barra do MSFS 2024 é uma página
web, e o simulador deixa ler essas páginas pelo endereço local 127.0.0.1:19999 (não precisa
do modo desenvolvedor nem de instalar nada). Aqui só se lê a janela "Comunicação":
quais respostas ela oferece. Quando há uma resposta pendente, o programa aperta Enter.

A janela do ATC precisa ficar aberta no simulador. Só usa a biblioteca padrão e nunca chama
o SimConnect (roda em thread própria).
"""

import base64
import http.client
import json
import os
import re
import socket
import struct
import threading
import time
import unicodedata

ENDERECO, PORTA = "127.0.0.1", 19999
PAINEL_ATC, PAINEL_BARRA = "PANEL_ATC", "PANEL_TOOLBAR_REWORKED"
INTERVALO = 1.0                 # s entre leituras da janela
ESPERA_REPETIR_S = 8            # s sem a lista mudar para tentar a mesma resposta de novo
MAX_TENTATIVAS = 3              # tentativas para a mesma lista de respostas
PRAZO_TROCA_S = 90              # s depois de responder em que ainda troca a frequência e chama
MAX_POR_MINUTO = 10             # trava: mais que isso é sinal de algo errado
ARQUIVO_REGISTRO = os.path.join(os.path.dirname(os.path.abspath(__file__)), "atc.log")
LIMITE_REGISTRO = 500_000       # bytes

# ---------------- Escolha da resposta (textos sem acento e em minúsculas) ----------------
# Inglês e português. Se o simulador usar outra palavra, ela aparece em atc.log.
CIENTE = re.compile(r"\b(acknowledge\w*|read ?back|roger|wilco|acus(ar|o)\b.*|confirmar|cotej\w+|"
                    r"ciente|recebid[oa]|recebimento|entendido|reconhec\w+)\b")
REPETIR = re.compile(r"\b(say again|repita|repetir|dizer novamente|diga novamente)\b")
RECUSA = re.compile(r"\b(unable|negative|negativo|incapaz|impossivel|cancel\w*|emergenc\w*|mayday)\b")
SINTONIZAR = re.compile(r"\b(tune|sintoniz\w+)\b")
CHAMAR = re.compile(r"^(contact|check ?in|call|contat\w+|contact\w+|chamar)\b")
TROCA = re.compile(r"\b(frequency|handoff|hand off|contact|frequencia|transferencia|contat\w+)\b")
# pedidos, submenus e estações gravadas: isso é decisão do piloto, nunca automático
DO_PILOTO = re.compile(r"\b(request\w*|solicit\w+|pedir|pedido|atis|awos|asos|ground services|"
                       r"servicos|options|opcoes|announce|anunciar|declare|declarar|missed approach|"
                       r"arremet\w+)\b|\. ?\. ?\.")


def simplificar(texto):
    """'3 - [Sintonizar Centro]' -> 'sintonizar centro'."""
    t = unicodedata.normalize("NFKD", str(texto or ""))
    t = "".join(c for c in t if not unicodedata.combining(c)).lower()
    return re.sub(r"^\s*\d+\s*[-.:)]\s*", "", t).strip(" []\t\r\n")


def escolher_resposta(opcoes, anteriores=(), em_troca=False):
    """
    Índice da resposta que se pode dar sozinho, ou None.
      opcoes     = textos da lista, na ordem da janela
      anteriores = textos que já estavam na lista antes da última resposta
      em_troca   = acabou de aceitar uma troca de frequência
    """
    textos = [simplificar(o) for o in opcoes]
    livres = [i for i, t in enumerate(textos)
              if t and not RECUSA.search(t) and not REPETIR.search(t)]
    for i in livres:
        if CIENTE.search(textos[i]):
            return i
    # "Repita" na lista = o ATC espera uma resposta: a primeira opção é aceitar
    if any(REPETIR.search(t) for t in textos) and 0 in livres \
            and not DO_PILOTO.search(textos[0]) and not SINTONIZAR.search(textos[0]):
        return 0
    if em_troca:
        antes = {simplificar(a) for a in anteriores}
        for i in livres:
            t = textos[i]
            if t not in antes and not DO_PILOTO.search(t) and (SINTONIZAR.search(t) or CHAMAR.search(t)):
                return i
    return None


# ---------------- Páginas do simulador ----------------
class ErroPagina(Exception):
    pass


class Pagina:
    """Conexão com uma página do simulador (WebSocket, só o necessário)."""

    def __init__(self, numero, tempo=4):
        self.numero = numero
        self.pedido = 0
        self.resto = b""
        self.s = socket.create_connection((ENDERECO, PORTA), timeout=tempo)
        try:
            chave = base64.b64encode(os.urandom(16)).decode()
            self.s.sendall((f"GET /devtools/inspector/{numero} HTTP/1.1\r\nHost: {ENDERECO}:{PORTA}\r\n"
                            "Upgrade: websocket\r\nConnection: Upgrade\r\n"
                            f"Sec-WebSocket-Key: {chave}\r\nSec-WebSocket-Version: 13\r\n\r\n").encode())
            while b"\r\n\r\n" not in self.resto:
                self._receber()
                if len(self.resto) > 65536:
                    raise ErroPagina("resposta inesperada")
            cabecalho, self.resto = self.resto.split(b"\r\n\r\n", 1)
            if b" 101" not in cabecalho.split(b"\r\n", 1)[0]:
                raise ErroPagina("o simulador recusou a leitura da janela")
        except Exception:
            self.fechar()
            raise

    def _receber(self):
        pedaco = self.s.recv(65536)
        if not pedaco:
            raise ErroPagina("a janela fechou a conexão")
        self.resto += pedaco

    def _ler(self, n):
        while len(self.resto) < n:
            self._receber()
        parte, self.resto = self.resto[:n], self.resto[n:]
        return parte

    def _enviar(self, codigo, dados):
        n = len(dados)
        cab = bytes([0x80 | codigo])
        if n < 126:
            cab += bytes([0x80 | n])
        elif n < 65536:
            cab += bytes([0x80 | 126]) + struct.pack(">H", n)
        else:
            cab += bytes([0x80 | 127]) + struct.pack(">Q", n)
        mascara = os.urandom(4)
        self.s.sendall(cab + mascara + bytes(b ^ mascara[i % 4] for i, b in enumerate(dados)))

    def _mensagem(self):
        """Próxima mensagem de texto (junta os pedaços e responde ao ping)."""
        partes = b""
        while True:
            b0, b1 = self._ler(2)
            n = b1 & 0x7F
            if n == 126:
                n = struct.unpack(">H", self._ler(2))[0]
            elif n == 127:
                n = struct.unpack(">Q", self._ler(8))[0]
            mascara = self._ler(4) if b1 & 0x80 else None
            dados = self._ler(n)
            if mascara:
                dados = bytes(b ^ mascara[i % 4] for i, b in enumerate(dados))
            codigo = b0 & 0x0F
            if codigo == 8:
                raise ErroPagina("a janela fechou a conexão")
            if codigo == 9:
                self._enviar(10, dados)
            elif codigo in (0, 1, 2):
                partes += dados
                if b0 & 0x80:
                    return partes.decode("utf-8", "replace")

    def avaliar(self, script):
        """Roda o script na página e devolve o resultado (o script devolve JSON em texto)."""
        self.pedido += 1
        self._enviar(1, json.dumps({"id": self.pedido, "method": "Runtime.evaluate",
                                    "params": {"expression": script, "returnByValue": True}}).encode())
        limite = time.time() + 5
        while time.time() < limite:
            resposta = json.loads(self._mensagem())
            if resposta.get("id") != self.pedido:
                continue                             # avisos da página: não interessam
            fora = resposta.get("result") or {}
            if fora.get("wasThrown") or "exceptionDetails" in fora or "error" in resposta:
                raise ErroPagina("a janela não entendeu a leitura")
            valor = (fora.get("result") or {}).get("value")
            return json.loads(valor) if isinstance(valor, str) and valor else None
        raise ErroPagina("a janela não respondeu")

    def fechar(self):
        try:
            self.s.close()
        except OSError:
            pass


def listar_paginas():
    """Números das páginas de janelas da barra (a mais nova por último)."""
    c = http.client.HTTPConnection(ENDERECO, PORTA, timeout=3)     # direto: ignora proxy do Windows
    try:
        c.request("GET", "/pagelist.json")
        paginas = json.loads(c.getresponse().read().decode("utf-8", "replace"))
    finally:
        c.close()
    return sorted(int(p["id"]) for p in paginas
                  if "/global/panel.html" in str(p.get("url", "")).lower())


# Scripts em JavaScript antigo (ES5): o navegador interno do simulador é de 2016.
JS_COMUM = """
function txt(e){var s='',n;for(n=e.firstChild;n;n=n.nextSibling){
  if(n.nodeType===3)s+=n.nodeValue;else if(n.nodeType===1)s+=txt(n);}return s;}
function limpo(e){return txt(e).replace(/\\s+/g,' ').replace(/^ | $/g,'');}
function botoes(){var a=document.querySelector('[name=Communications_ATC]');if(!a)return [];
  var q=a.querySelectorAll('[name=TextButton_Small_Value]'),r=[],i,f,c,t;
  for(i=0;i<q.length;i++){f=q[i].visualFlags||{};c=q[i].querySelector('[name=Content] [name=Text]');
    t=c?limpo(c):'';if(t&&!f.disabled&&!f.locked)r.push({e:q[i],t:t});}return r;}
"""
JS_QUEM = """(function(){var p=document.querySelector('ui-panel'),i=p&&p.m_panelInfos;
return JSON.stringify(i&&i.panelID?String(i.panelID):'');})()"""
JS_LER = "(function(){" + JS_COMUM + """
var b=botoes(),o=[],i,a=document.querySelector('[name=Communications_ATC]'),m='';
for(i=0;i<b.length;i++)o.push(b[i].t);
var c=a&&a.querySelector('[name=Chat_Container] virtual-list-v2');if(c)m=limpo(c).slice(-300);
var f=document.querySelector('[name=Communications_Focused]'),g=f&&f.manipulator;
return JSON.stringify({aba:!!a,opcoes:o,mensagens:m,
  estacao:g&&g.m_strCurrentAgentName?String(g.m_strCurrentAgentName):''});})()"""
JS_CLICAR = "(function(){" + JS_COMUM + """
var alvo=%s,b=botoes(),i;for(i=0;i<b.length;i++)if(b[i].t===alvo){b[i].e.click();return 'true';}
return 'false';})()"""
JS_BARRA = """(function(){var q=document.querySelectorAll('[name=IconButton_ToolBar]'),i,m,d;
for(i=0;i<q.length;i++){m=q[i].manipulator;d=m&&typeof m.getData==='function'?m.getData():null;
  d=d&&d.panelData;if(d&&d.id==='PANEL_ATC'){var antes=String(d.state||'');
    if(%s||antes==='Invisible'||antes==='Unset'||antes==='')m._toggleVisible();
    return JSON.stringify(antes||'Invisible');}}
return 'null';})()"""


# ---------------- Enter ----------------
def simulador_na_frente(achar_janela):
    """True se a janela do simulador está em primeiro plano (o Enter iria para ela)."""
    if os.name != "nt":
        return False
    import ctypes
    hwnd, _ = achar_janela()
    frente = ctypes.WinDLL("user32").GetForegroundWindow()
    return bool(hwnd) and hwnd == frente


def apertar_enter():
    import ctypes
    user32 = ctypes.WinDLL("user32")
    VK_RETURN, SCAN_ENTER, KEYUP = 0x0D, 0x1C, 0x0002
    user32.keybd_event(VK_RETURN, SCAN_ENTER, 0, 0)
    time.sleep(0.05)
    user32.keybd_event(VK_RETURN, SCAN_ENTER, KEYUP, 0)


# ---------------- Vigia ----------------
class VigiaATC:
    """
    Lê a janela do ATC e responde. O programa principal fornece:
      ligado()   -> True se a resposta automática está ligada e o simulador conectado
      voando()   -> True se a simulação está correndo (com o menu aberto, Enter apertaria o menu)
      no_ar()    -> True se o avião está fora do chão
      espera()   -> segundos entre a mensagem chegar e a resposta
      na_frente()-> True se o simulador está em primeiro plano
      enter()    -> aperta Enter
      avisar(texto, cor) -> registro de eventos ("ok", "meio", "ruim")
    """

    def __init__(self, ligado, voando, no_ar, espera, na_frente, enter, avisar):
        self.ligado, self.voando, self.no_ar, self.espera = ligado, voando, no_ar, espera
        self.na_frente, self.enter, self.avisar = na_frente, enter, avisar
        self.estado = {"situacao": "desligado", "resposta": None, "hora": None, "opcoes": [],
                       "mensagem": None, "estacao": None}
        self.pagina = None
        self.quem = {}                  # número da página -> painel
        self.pedido_janela = False
        self.falha_janela = None        # chamada se não der para abrir pela barra
        self._zerar()

    def _zerar(self):
        self.abriu = False              # abre a janela sozinho só uma vez por conexão
        self.lista, self.desde = None, 0.0
        self.normais = ()               # última lista sem nada pendente: não é novidade
        self.tentativas, self.ultima = 0, 0.0
        self.anteriores, self.troca_ate = (), 0.0
        self.respostas = []             # horários, para a trava
        self.travado = False
        self.mensagem_vista = None

    # ---- páginas ----
    def _soltar(self):
        if self.pagina is not None:
            self.pagina.fechar()
            self.pagina = None

    def _achar(self, painel):
        """Página mais nova do painel. Reaproveita a conexão com a janela do ATC."""
        numeros = listar_paginas()
        self.quem = {n: p for n, p in self.quem.items() if n in numeros}
        for n in reversed(numeros):
            if n not in self.quem:
                try:
                    pg = Pagina(n)
                    try:
                        dono = pg.avaliar(JS_QUEM)
                    finally:
                        pg.fechar()
                except (OSError, ValueError, ErroPagina):
                    continue                        # carregando ou fechando: tenta no próximo ciclo
                if not dono:
                    continue
                self.quem[n] = dono
            if self.quem[n] == painel:
                return n
        return None

    def _barra(self, alternar):
        """Abre a janela do ATC (ou alterna) pela barra. Devolve o estado de antes, ou None."""
        n = self._achar(PAINEL_BARRA)
        if n is None:
            return None
        pg = Pagina(n)
        try:
            return pg.avaliar(JS_BARRA % ("true" if alternar else "false"))
        finally:
            pg.fechar()

    # ---- registro ----
    def _anotar(self, texto):
        """atc.log: listas recebidas e respostas dadas, para acertar as palavras se faltar alguma."""
        try:
            novo = os.path.exists(ARQUIVO_REGISTRO) and os.path.getsize(ARQUIVO_REGISTRO) > LIMITE_REGISTRO
            with open(ARQUIVO_REGISTRO, "w" if novo else "a", encoding="utf-8") as f:
                f.write(f"{time.strftime('%d/%m %H:%M:%S')}  {texto}\n")
        except OSError:
            pass

    # ---- ciclo ----
    def ciclo(self):
        if self.pedido_janela:
            self.pedido_janela = False
            try:
                antes = self._barra(True)
            except (OSError, ValueError, ErroPagina):
                antes = None
            if antes is None and self.falha_janela:
                self.falha_janela()
            self.abriu = True                       # o jogador decidiu: não reabrir por conta própria
        self.correndo = self.voando()               # lido todo ciclo: compara o relógio do simulador
        if not self.ligado():
            self._soltar()
            self._zerar()
            self.estado.update(situacao="desligado", opcoes=[])
            return
        try:
            numero = self._achar(PAINEL_ATC)
            lido = None
            if numero is not None:
                if self.pagina is None or self.pagina.numero != numero:
                    self._soltar()
                    self.pagina = Pagina(numero)
                lido = self.pagina.avaliar(JS_LER)
            elif not self.abriu:
                self.abriu = self._barra(False) is not None
        except (OSError, ValueError, http.client.HTTPException, ErroPagina) as ex:
            self._soltar()
            self.lista = None
            sem_porta = isinstance(ex, ConnectionRefusedError)
            self.estado.update(situacao="não consigo ler a janela do ATC (só funciona no MSFS 2024)"
                               if sem_porta else "tentando ler a janela do ATC…", opcoes=[])
            return
        if lido is None:
            self._soltar()
            self.lista = None
            self.estado.update(situacao="abra a janela do ATC no simulador", opcoes=[])
            return
        self._tratar(lido, time.time())

    def _tratar(self, lido, agora):
        opcoes = lido.get("opcoes") or []
        mensagem = lido.get("mensagens") or None
        self.estado.update(opcoes=opcoes, estacao=lido.get("estacao") or None, mensagem=mensagem)
        if mensagem != self.mensagem_vista:
            self.mensagem_vista = mensagem
            self._anotar(f"mensagens: {mensagem}")
        if opcoes != self.lista:
            self.lista, self.desde, self.tentativas = opcoes, agora, 0
            self._anotar(f"respostas ({lido.get('estacao') or '---'}): {' | '.join(opcoes) or 'nenhuma'}")
        if self.travado:
            self.estado["situacao"] = "parado: respostas demais em 1 minuto (desligue e ligue de novo)"
            return
        if not lido.get("aba"):
            self.estado["situacao"] = "escolha a aba COM1 na janela do ATC"
            return
        i = escolher_resposta(opcoes, self.anteriores, agora < self.troca_ate)
        if i is None:
            if opcoes:
                self.normais = tuple(opcoes)
            self.estado["situacao"] = "vigiando"
            return
        if self.tentativas >= MAX_TENTATIVAS:
            self.estado["situacao"] = "o ATC não aceitou a resposta: responda você"
            return
        if not self.correndo:
            self.estado["situacao"] = "simulador parado: respondo quando voltar"
            return
        self.estado["situacao"] = "respondendo…"
        if agora - self.desde < self.espera():
            return
        if self.tentativas and agora - self.ultima < ESPERA_REPETIR_S:
            return
        self._responder(opcoes, i, agora)

    def _responder(self, opcoes, i, agora):
        texto = opcoes[i]
        # Enter vale para a primeira resposta e com o simulador na frente. Fora disso (outra
        # janela em uso, outra opção, ou o Enter não pegou) toca direto no botão da janela.
        usa_enter = i == 0 and self.tentativas == 0 and self.na_frente()
        if usa_enter:
            self.enter()
        else:
            try:
                if not self.pagina.avaliar(JS_CLICAR % json.dumps(texto)):
                    return                          # a lista mudou: decide de novo no próximo ciclo
            except (OSError, ValueError, ErroPagina):
                self._soltar()                      # pode ter ido: conta como tentativa
        self.tentativas += 1
        self.ultima = agora
        if self.tentativas == MAX_TENTATIVAS:
            self.avisar(f"ATC: a resposta \"{texto}\" não está sendo aceita. Responda você.", "ruim")
        limpo = simplificar(texto)
        if CIENTE.search(limpo) or not (SINTONIZAR.search(limpo) or CHAMAR.search(limpo)):
            # em voo a troca nem sempre é citada: vale se der para saber o que é novidade na lista
            troca = TROCA.search(limpo) or (self.no_ar() and self.normais)
            self.troca_ate = agora + PRAZO_TROCA_S if troca else 0.0
            self.anteriores = self.normais + tuple(opcoes)
        elif CHAMAR.search(limpo):
            self.troca_ate = 0.0                            # chamou a nova estação: fim da troca
        como = "Enter" if usa_enter else "botão da janela"
        self._anotar(f"RESPOSTA ({como}, tentativa {self.tentativas}): {texto}")
        self.avisar(f"ATC respondido ({como}): {texto}", "ok")
        self.estado.update(resposta=texto, hora=time.strftime("%H:%M"))
        self.respostas = [t for t in self.respostas if agora - t < 60] + [agora]
        if len(self.respostas) > MAX_POR_MINUTO:
            self.travado = True
            self.avisar("Resposta automática ao ATC parada: respostas demais em 1 minuto.", "ruim")

    def iniciar(self, parar):
        def laco():
            while not parar.wait(INTERVALO):
                try:
                    self.ciclo()
                except Exception as ex:             # nunca derruba o programa
                    self._soltar()
                    self._anotar(f"erro: {type(ex).__name__}: {ex}")
            self._soltar()
        threading.Thread(target=laco, daemon=True).start()
