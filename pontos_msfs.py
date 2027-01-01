"""
Pontos de navegação e cartas de aproximação, direto da base de dados do simulador.

O SimBrief não manda os pontos das cartas de aproximação. O MSFS tem todos eles e os entrega por
SimConnect ("facility data"), mas o SimConnect.dll que vem no pacote Python é de antes desses
comandos. Por isso este módulo conversa direto com o simulador pelo mesmo canal que a DLL usa
(um "named pipe" do Windows), com uma conexão própria, aberta só durante cada consulta.

Não usa a conexão do piloto auxiliar: pode ser chamado de qualquer thread. Só lê, não comanda nada.
Formato das mensagens conferido no projeto node-simconnect (nenhum código copiado).
"""
import math
import os
import struct
import threading
import time

PIPE = r"\\.\pipe\Microsoft Flight Simulator\SimConnect"
PROTOCOLO = 5                       # MSFS 2020; o MSFS 2024 também aceita
PES_POR_METRO = 3.280839895
ESPERA_ABRIR_S = 5.0
ESPERA_PONTO_S = 4.0                # s sem chegar nada até desistir
ESPERA_APROX_S = 8.0

# comandos enviados
ABRIR, DEFINIR, PEDIR = 0x01, 0x45, 0x46
# mensagens recebidas
R_ERRO, R_ABERTO, R_SAIU, R_DADO, R_FIM, R_LISTA = 1, 2, 3, 28, 29, 30
# tipos de dado
T_APROX, T_TRANSICAO, T_PERNA_TRANS, T_PERNA_FINAL, T_PONTO = 5, 6, 7, 8, 21

PERNA = [("FIX_ICAO", "8s"), ("FIX_REGION", "8s"), ("FIX_TYPE", "i"), ("FIX_LATITUDE", "d"),
         ("FIX_LONGITUDE", "d"), ("APPROACH_ALT_DESC", "i"), ("ALTITUDE1", "f"), ("ALTITUDE2", "f"),
         ("IS_MAP", "i")]
APROX = [("TYPE", "i"), ("SUFFIX", "i"), ("RUNWAY_NUMBER", "i"), ("RUNWAY_DESIGNATOR", "i")]
TRANSICAO = [("NAME", "8s")]
PONTO = [("LATITUDE", "d"), ("LONGITUDE", "d"), ("ICAO", "8s"), ("REGION", "8s")]
FORMATOS = {T_APROX: APROX, T_TRANSICAO: TRANSICAO, T_PERNA_TRANS: PERNA, T_PERNA_FINAL: PERNA,
            T_PONTO: PONTO}

TIPOS_APROX = {1: "GPS", 2: "VOR", 3: "NDB", 4: "ILS", 5: "LOC", 6: "SDF", 7: "LDA", 8: "VOR/DME",
               9: "NDB/DME", 10: "RNAV", 11: "LOC BC"}
LADOS = {1: "L", 2: "R", 3: "C", 4: "W", 5: "A", 6: "B"}


class ErroPontos(Exception):
    """Mensagem pronta para mostrar ao jogador."""


class _Pipe:
    """O canal do SimConnect no Windows, com espera limitada (o simulador pode não responder)."""

    def __init__(self, caminho=PIPE):
        import ctypes
        import msvcrt
        from ctypes import wintypes
        for tentativa in range(5):
            try:
                self._fd = os.open(caminho, os.O_RDWR | os.O_BINARY)
                break
            except OSError as ex:               # todas as entradas podem estar ocupadas por um instante
                if tentativa == 4:
                    raise ErroPontos("Simulador não encontrado. Abra o MSFS e tente de novo."
                                     if isinstance(ex, FileNotFoundError) else
                                     "O simulador não aceitou a consulta. Tente de novo.") from None
                time.sleep(0.2)
        self._alca = wintypes.HANDLE(msvcrt.get_osfhandle(self._fd))
        self._espiar = ctypes.WinDLL("kernel32", use_last_error=True).PeekNamedPipe
        self._espiar.argtypes = [wintypes.HANDLE, wintypes.LPVOID, wintypes.DWORD, wintypes.LPVOID,
                                 ctypes.POINTER(wintypes.DWORD), wintypes.LPVOID]
        self._espiar.restype = wintypes.BOOL
        self._quantos = wintypes.DWORD(0)
        self._ref = ctypes.byref(self._quantos)

    def escrever(self, dados):
        while dados:
            dados = dados[os.write(self._fd, dados):]

    def ler(self, prazo):
        """O que já chegou; b"" se nada chegou até o prazo."""
        while True:
            if not self._espiar(self._alca, None, 0, None, self._ref, None):
                raise ErroPontos("O simulador fechou a conexão.")
            if self._quantos.value:
                return os.read(self._fd, min(self._quantos.value, 65536))
            if time.monotonic() >= prazo:
                return b""
            time.sleep(0.01)

    def fechar(self):
        os.close(self._fd)


def _texto(b):
    return b.split(b"\0")[0].decode("latin-1").strip()


class Conexao:
    """Uma consulta ao simulador. Usar com "with"."""

    def __init__(self, canal=None):
        self._canal = canal or _Pipe()
        self._enviados = 0
        self._resto = b""
        self._definicao = 0
        try:
            self._enviar(ABRIR, struct.pack("<256sIB3sIIII", b"FlightBag pontos", 0, 0, b"HK", 11, 0, 62651, 3))
            self._esperar({R_ABERTO}, ESPERA_ABRIR_S)
        except BaseException:
            self._canal.fechar()
            raise

    def __enter__(self):
        return self

    def __exit__(self, *_):
        self._canal.fechar()

    def _enviar(self, comando, corpo):
        self._canal.escrever(struct.pack("<iiIi", 16 + len(corpo), PROTOCOLO, 0xF0000000 | comando,
                                         self._enviados) + corpo)
        self._enviados += 1

    def _mensagem(self, prazo):
        """Próxima mensagem (tipo, corpo) ou None se o tempo acabou."""
        while True:
            if len(self._resto) >= 4:
                tamanho = struct.unpack_from("<i", self._resto)[0]
                if tamanho < 12:
                    raise ErroPontos("Resposta do simulador em formato desconhecido.")
                if len(self._resto) >= tamanho:
                    msg, self._resto = self._resto[:tamanho], self._resto[tamanho:]
                    return struct.unpack_from("<I", msg, 8)[0], msg[12:]
            pedaco = self._canal.ler(prazo)
            if not pedaco:
                return None
            self._resto += pedaco

    def _esperar(self, tipos, espera):
        prazo = time.monotonic() + espera
        while True:
            m = self._mensagem(prazo)
            if m is None:
                raise ErroPontos("O simulador não respondeu. Entre no voo e tente de novo.")
            if m[0] in tipos:
                return m
            if m[0] == R_SAIU:
                raise ErroPontos("O simulador foi fechado.")
            if m[0] == R_ERRO:
                raise ErroPontos("O simulador recusou a consulta.")

    def consultar(self, campos, icao, regiao="", espera=ESPERA_PONTO_S):
        """Devolve (dados, lista). dados = [(tipo, id, id do pai, campos)]; lista = pontos com o mesmo
        nome em regiões diferentes. Os dois vazios: o simulador não conhece esse nome."""
        self._definicao += 1
        pedido = self._definicao
        for c in campos:
            self._enviar(DEFINIR, struct.pack("<I256s", pedido, c.encode("ascii")))
        nosso = self._enviados
        self._enviar(PEDIR, struct.pack("<II16s4s", pedido, pedido, icao.encode("ascii", "ignore"),
                                        regiao.encode("ascii", "ignore")))
        dados, lista = [], []
        prazo = time.monotonic() + espera
        while True:
            m = self._mensagem(prazo)
            if m is None:
                if dados:
                    raise ErroPontos("A resposta do simulador veio incompleta. Tente de novo.")
                return [], []
            prazo = time.monotonic() + espera           # aeroporto grande: centenas de mensagens
            tipo, corpo = m
            if tipo == R_SAIU:
                raise ErroPontos("O simulador foi fechado.")
            if tipo == R_ERRO:
                if struct.unpack_from("<I", corpo, 4)[0] == nosso:
                    return [], []                       # nome desconhecido
                raise ErroPontos("Esta versão do simulador não aceita a consulta de pontos.")
            if tipo == R_FIM and struct.unpack_from("<I", corpo)[0] == pedido:
                return dados, lista
            if tipo == R_DADO and struct.unpack_from("<I", corpo)[0] == pedido:
                _, unico, pai, qual = struct.unpack_from("<4I", corpo)
                if qual in FORMATOS:
                    dados.append((qual, unico, pai, _campos(FORMATOS[qual], corpo[28:])))
            if tipo == R_LISTA and struct.unpack_from("<I", corpo)[0] == pedido:
                _, quantos, parte, partes = struct.unpack_from("<4I", corpo)
                passo = 39                              # letra, nome 6, região 3, aeroporto 5, lat, lon, alt
                if len(corpo) - 16 < quantos * passo:
                    raise ErroPontos("Resposta do simulador em formato desconhecido.")
                for i in range(quantos):
                    letra, nome, reg, _ap, lat, lon, _alt = struct.unpack_from(
                        "<c6s3s5sddd", corpo, 16 + i * passo)
                    lista.append({"nome": _texto(nome), "regiao": _texto(reg),
                                  "tipo": letra.decode("latin-1"), "lat": lat, "lon": lon})
                if parte + 1 >= partes:
                    return dados, lista


def _campos(formato, corpo):
    f = "<" + "".join(t for _, t in formato)
    # no fim pode haver preenchimento até múltiplo de 4; faltar ou sobrar mais é formato diferente
    if not 0 <= len(corpo) - struct.calcsize(f) < 4:
        raise ErroPontos("Resposta do simulador em formato desconhecido.")
    return {n: _texto(v) if isinstance(v, bytes) else v
            for (n, _), v in zip(formato, struct.unpack_from(f, corpo))}


def _posicao_ok(lat, lon):
    return (math.isfinite(lat) and math.isfinite(lon) and abs(lat) <= 90 and abs(lon) <= 180
            and (abs(lat) > 0.0001 or abs(lon) > 0.0001))


def _definicao(nome, formato, dentro=()):
    return ["OPEN " + nome] + [c for c, _ in formato] + list(dentro) + ["CLOSE " + nome]


def procurar(nome, conexao=None):
    """Pontos do simulador com esse nome, no mundo todo: [{nome, regiao, tipo, lat, lon}]."""
    def consulta(c):
        dados, lista = c.consultar(_definicao("WAYPOINT", PONTO), nome)
        achados = [{"nome": v["ICAO"] or nome, "regiao": v["REGION"], "tipo": "W",
                    "lat": v["LATITUDE"], "lon": v["LONGITUDE"]} for t, _, _, v in dados if t == T_PONTO]
        return [p for p in achados + lista if _posicao_ok(p["lat"], p["lon"])]
    if conexao is not None:
        return consulta(conexao)
    with Conexao() as c:
        return consulta(c)


def altitude_da_perna(p):
    """Altitude da carta em pés, ou None. "Entre duas": a mais baixa das duas."""
    desc = p["APPROACH_ALT_DESC"]
    a1, a2 = (round(p[k] * PES_POR_METRO) if math.isfinite(p[k]) else 0 for k in ("ALTITUDE1", "ALTITUDE2"))
    if desc not in (1, 2, 3, 4):
        return None
    valores = [a for a in ((a1, a2) if desc == 4 else (a1,)) if a > 0]
    return min(valores) if valores else None


def _pontos(pernas):
    """Pernas -> pontos em ordem, sem pista, sem repetir e só até o ponto de aproximação perdida."""
    saida = []
    for p in pernas:
        tipo = chr(p["FIX_TYPE"]) if 32 < p["FIX_TYPE"] < 127 else ""
        if p["FIX_ICAO"] and tipo not in ("R", "A") and _posicao_ok(p["FIX_LATITUDE"], p["FIX_LONGITUDE"]):
            alt = altitude_da_perna(p)
            if saida and saida[-1]["nome"] == p["FIX_ICAO"]:
                if alt is not None:             # espera ou curva de reversão no mesmo ponto
                    saida[-1]["alt"] = alt
            else:
                saida.append({"nome": p["FIX_ICAO"], "regiao": p["FIX_REGION"], "lat": p["FIX_LATITUDE"],
                              "lon": p["FIX_LONGITUDE"], "alt": alt})
        if p["IS_MAP"]:
            break
    return saida


def nome_da_aproximacao(a):
    numero = a["RUNWAY_NUMBER"]
    pista = f"{numero:02d}{LADOS.get(a['RUNWAY_DESIGNATOR'], '')}" if 1 <= numero <= 36 else ""
    letra = chr(a["SUFFIX"]) if 48 <= a["SUFFIX"] <= 90 else ""
    return " ".join(x for x in (TIPOS_APROX.get(a["TYPE"], "Aproximação"), letra, pista) if x)


def montar_aproximacoes(dados):
    """Mensagens do simulador -> [{nome, pontos, transicoes: [{nome, pontos}]}], por nome."""
    aprox, trans, pernas = {}, {}, {}
    ultima_aprox = ultima_trans = None
    for tipo, unico, pai, v in dados:
        if tipo == T_APROX:
            ultima_aprox, ultima_trans = unico, None
            aprox[unico] = {"nome": nome_da_aproximacao(v), "transicoes": []}
        elif tipo == T_TRANSICAO:
            dono = pai if pai in aprox else ultima_aprox
            ultima_trans = unico
            trans[unico] = {"nome": v["NAME"]}
            if dono in aprox:
                aprox[dono]["transicoes"].append(unico)
        elif tipo == T_PERNA_TRANS:
            pernas.setdefault(pai if pai in trans else ultima_trans, []).append(v)
        elif tipo == T_PERNA_FINAL:
            pernas.setdefault(pai if pai in aprox else ultima_aprox, []).append(v)
    saida = []
    for id_, a in aprox.items():
        transicoes = []
        for t in a["transicoes"]:
            pts = _pontos(pernas.get(t, []))
            if pts:
                transicoes.append({"nome": trans[t]["nome"] or pts[0]["nome"], "pontos": pts})
        finais = _pontos(pernas.get(id_, []))
        if finais or transicoes:
            saida.append({"nome": a["nome"], "pontos": finais,
                          "transicoes": sorted(transicoes, key=lambda t: t["nome"])})
    return sorted(saida, key=lambda a: (a["nome"].split()[-1], a["nome"]))


_guardadas = {}                     # ICAO -> aproximações (valem até o programa fechar)
_trava = threading.Lock()


def aproximacoes(icao, conexao=None):
    """Aproximações do aeroporto na base do simulador. Lista vazia se ele não tem nenhuma."""
    icao = icao.upper()
    with _trava:                    # duas telas pedindo juntas: uma consulta só
        if icao not in _guardadas:
            perna = [c for c, _ in PERNA]
            campos = _definicao("AIRPORT", [], _definicao("APPROACH", APROX, (
                ["OPEN FINAL_APPROACH_LEG"] + perna + ["CLOSE FINAL_APPROACH_LEG"]
                + _definicao("APPROACH_TRANSITION", TRANSICAO,
                             ["OPEN APPROACH_LEG"] + perna + ["CLOSE APPROACH_LEG"]))))
            if conexao is not None:
                dados, _ = conexao.consultar(campos, icao, espera=ESPERA_APROX_S)
            else:
                with Conexao() as c:
                    dados, _ = c.consultar(campos, icao, espera=ESPERA_APROX_S)
            lista = montar_aproximacoes(dados)
            if not lista:
                return []           # não guarda: pode ter sido falta de resposta
            _guardadas[icao] = lista
        return _guardadas[icao]


def guardadas(icao):
    """O que já foi lido, sem consultar o simulador."""
    return _guardadas.get((icao or "").upper()) or []
