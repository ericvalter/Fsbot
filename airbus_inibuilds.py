"""
Airbus da iniBuilds que vêm com o MSFS 2024 (hoje: A321LR).

Esses aviões têm piloto automático próprio: as variáveis padrão do simulador
(AUTOPILOT_MASTER, AUTOPILOT_HEADING_LOCK...) podem ficar desligadas com o AP1
ligado. O estado de verdade está nas variáveis locais do avião ("L:INI_...").

Tudo aqui é chamado só pela thread do laço principal (regra do SimConnect).
"""
import time

# pedaços do nome (TITLE / ATC_MODEL) que identificam o avião. O A321LR do MSFS 2024
# se apresenta só como "A321".
NOMES = ("A321", "A21N")
# A321 de outros fabricantes: têm variáveis diferentes, ficam na leitura padrão
OUTROS_FABRICANTES = ("FENIX", "FNX", "FSLABS", "FLIGHTSIMLABS", "FLYBYWIRE", "A32NX",
                      "LATINVFR", "HEADWIND")

LEITURAS = [
    ("ap1", "INI_ap1_on"),
    ("ap2", "INI_ap2_on"),
    ("hdg_gerenciado", "INI_FCU_HDG_DOT"),      # bolinha ao lado do HDG: NAV ativo ou armado
    ("hdg_tracos", "INI_FCU_HDG_DASHED"),       # HDG mostra "---": modo gerenciado
    ("trk_fpa", "INI_TRACK_FPA_STATE"),         # 1 = o knob seleciona TRK, não HDG
    ("loc", "INI_LOCALIZER_BUTTON"),            # LOC armado
    ("appr", "INI_APPROACH_BUTTON"),            # APPR armado
    ("athr", "INI_ATHR_LIGHT"),
    ("autobrake", "INI_AUTOBRAKE_LEVEL"),
    ("spoiler_armado", "INI_SPOILERS_ARMED"),
]
KNOB_HDG = "INI_HEADING_DIAL"                   # graus; escrever aqui muda o mostrador e o HDG
POR_CICLO = 2
FALHAS_PARA_ESQUECER = 3                        # leituras perdidas seguidas até virar "sem leitura"


def e_inibuilds(nome_aviao):
    nome = (nome_aviao or "").upper()
    return any(n in nome for n in NOMES) and not any(f in nome for f in OUTROS_FABRICANTES)


def _ligado(v):
    return isinstance(v, (int, float)) and v > 0.5


class Leitor:
    """Lê as variáveis locais em rodízio e resume o estado do piloto automático."""

    def __init__(self, sm, criar_pedido=None):
        if criar_pedido is None:
            from SimConnect.RequestList import Request
            criar_pedido = Request
        self._criar = lambda nome, gravar=False: criar_pedido(
            (b"L:" + nome.encode(), b"Number"), sm, _time=50, _settable=gravar)
        self._pedidos = {chave: self._criar(nome) for chave, nome in LEITURAS}
        self._knob = self._criar(KNOB_HDG, True)
        self.valores = {}
        self._falhas = {}
        self._posicao = 0

    def pedidos_da_vez(self, todas=False):
        """Pedidos que o próximo `atualizar` vai ler, para serem feitos juntos com os outros."""
        n = len(LEITURAS) if todas else POR_CICLO
        return [self._pedidos[LEITURAS[(self._posicao + i) % len(LEITURAS)][0]] for i in range(n)]

    def atualizar(self, todas=False):
        for _ in range(len(LEITURAS) if todas else POR_CICLO):
            chave = LEITURAS[self._posicao][0]
            self._posicao = (self._posicao + 1) % len(LEITURAS)
            try:
                v = self._pedidos[chave].value
            except Exception:
                v = None
            if isinstance(v, (int, float)):
                self.valores[chave], self._falhas[chave] = v, 0
            else:                       # uma leitura perdida não pode parecer "AP desligou"
                self._falhas[chave] = self._falhas.get(chave, 0) + 1
                if self._falhas[chave] >= FALHAS_PARA_ESQUECER:
                    self.valores[chave] = None

    def ler_ja(self, chave):
        """Lê uma variável agora, fora do rodízio (None se a leitura se perdeu)."""
        try:
            v = self._pedidos[chave].value
        except Exception:
            return None
        if isinstance(v, (int, float)):
            self.valores[chave], self._falhas[chave] = v, 0
            return v
        return None

    def ap_ligado(self, mestre_padrao):
        """AP1, AP2 ou o AUTOPILOT_MASTER padrão. None se nada foi lido."""
        sinais = [self.valores.get("ap1"), self.valores.get("ap2"), mestre_padrao]
        if not any(isinstance(v, (int, float)) for v in sinais):
            return None
        return any(_ligado(v) for v in sinais)

    def modo_lateral(self):
        """'HDG', 'NAV', 'TRK' ou 'LOC' com o AP1/AP2 ligado; None se os dois estão
        desligados ou se falta alguma leitura (sem certeza, não se mexe no HDG)."""
        v = self.valores
        if not (_ligado(v.get("ap1")) or _ligado(v.get("ap2"))):
            return None
        chaves = ("hdg_gerenciado", "hdg_tracos", "trk_fpa", "loc", "appr")
        if any(not isinstance(v.get(k), (int, float)) for k in chaves):
            return None
        if _ligado(v["loc"]) or _ligado(v["appr"]):
            return "LOC"
        if _ligado(v["hdg_gerenciado"]) or _ligado(v["hdg_tracos"]):
            return "NAV"
        return "TRK" if _ligado(v["trk_fpa"]) else "HDG"

    def descricao(self, ligado):
        """Texto para a tela Voo."""
        if ligado is None:
            return None
        if not ligado:
            return "DESLIGADO"
        aps = "+".join(n for n, k in (("AP1", "ap1"), ("AP2", "ap2")) if _ligado(self.valores.get(k)))
        modo = self.modo_lateral()
        return "LIGADO" + (f" ({aps}{', ' + modo if modo else ''})" if aps else "")

    def girar_hdg(self, alvo, ler_hdg, espera_s=2.0):
        """Escreve o HDG no knob do avião e confere pelo HDG padrão do simulador.
        Devolve o HDG lido se chegou no alvo, senão None (quem chama usa os cliques)."""
        alvo = round(alvo) % 360
        try:
            self._knob.value = float(alvo)
        except Exception:
            return None
        fim = time.time() + espera_s
        while time.time() < fim:
            time.sleep(0.1)
            hdg = ler_hdg()
            if hdg is not None and abs((hdg - alvo + 180) % 360 - 180) <= 0.5:
                return hdg
        return None
