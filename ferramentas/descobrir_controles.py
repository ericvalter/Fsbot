"""
Descobre quais controles internos ("input events" do MSFS 2024) mudam quando você
clica em algo na cabine — por exemplo autobrake e ground spoilers do A400M, que
ignoram os comandos padrão.

Uso (simulador aberto, avião carregado, de preferência parado no chão):
    py ferramentas\\descobrir_controles.py

1. O script lista os controles do avião (e já mostra os que têm BRAKE/SPOILER no nome).
2. Ele tira uma "foto" dos valores. Você clica no controle na cabine e aperta Enter.
3. Ele mostra o que mudou. Repita quantas vezes quiser; "q" sai.
4. No fim, copie o RESUMO e mande no chat.

Precisa de um SimConnect.dll novo (do MSFS 2024 SDK). O script procura sozinho;
se não achar, ele explica como conseguir.
"""
import ctypes
import glob
import os
import struct
import sys
import time
from ctypes import wintypes

FUNCOES_NOVAS = ("SimConnect_EnumerateInputEvents", "SimConnect_GetInputEvent", "SimConnect_SetInputEvent")
RECV_EXCEPTION, RECV_OPEN, RECV_QUIT = 1, 2, 3
RECV_ENUMERATE_INPUT_EVENTS, RECV_GET_INPUT_EVENT = 34, 35     # ids do SDK do MSFS 2024
TAM_DESCRITOR = 64 + 8 + 4                                       # Name[64], Hash (u64), tipo (u32)


def candidatos_dll():
    lugares = []
    for var in ("MSFS2024_SDK", "MSFS_SDK"):
        raiz = os.environ.get(var)
        if raiz:
            lugares.append(os.path.join(raiz, "SimConnect SDK", "lib", "SimConnect.dll"))
    for raiz in ("C:\\MSFS 2024 SDK", "C:\\MSFS SDK", "D:\\MSFS 2024 SDK", "D:\\MSFS SDK"):
        lugares.append(os.path.join(raiz, "SimConnect SDK", "lib", "SimConnect.dll"))
    aqui = os.path.dirname(os.path.abspath(__file__))
    lugares += [os.path.join(aqui, "SimConnect.dll"), os.path.join(os.path.dirname(aqui), "SimConnect.dll")]
    try:
        import SimConnect as pacote
        lugares.append(os.path.join(os.path.dirname(pacote.__file__), "SimConnect.dll"))
    except Exception:
        pass
    for padrao in ("C:\\Program Files*\\*\\SimConnect.dll", "C:\\Program Files*\\*\\*\\SimConnect.dll"):
        lugares += glob.glob(padrao)
    vistos, saida = set(), []
    for c in lugares:
        c = os.path.normcase(os.path.abspath(c))
        if c not in vistos and os.path.exists(c):
            vistos.add(c)
            saida.append(c)
    return saida


def carregar_dll():
    testadas = []
    for caminho in candidatos_dll():
        try:
            dll = ctypes.WinDLL(caminho)
        except OSError as ex:
            testadas.append(f"{caminho} (não carregou: {ex})")
            continue
        faltam = [f for f in FUNCOES_NOVAS if not hasattr(dll, f)]
        if not faltam:
            return dll, caminho
        testadas.append(f"{caminho} (antiga: sem {', '.join(faltam)})")
    print("Não achei um SimConnect.dll com suporte a input events.")
    for t in testadas:
        print("   testado:", t)
    print("\nComo resolver: instale o MSFS 2024 SDK (grátis). No simulador: Opções > Geral >\n"
          "Desenvolvedor > ligar o Modo Desenvolvedor; no menu que aparece no topo, Ajuda >\n"
          "SDK Installer. Depois copie 'SimConnect SDK\\lib\\SimConnect.dll' do SDK para a\n"
          "pasta ferramentas do Fsbot e rode de novo.")
    sys.exit(1)


class Conexao:
    def __init__(self, dll):
        self.dll = dll
        self.h = wintypes.HANDLE()
        dll.SimConnect_Open.argtypes = [ctypes.POINTER(wintypes.HANDLE), ctypes.c_char_p, wintypes.HWND,
                                        wintypes.DWORD, wintypes.HANDLE, wintypes.DWORD]
        dll.SimConnect_GetNextDispatch.argtypes = [wintypes.HANDLE, ctypes.POINTER(ctypes.c_void_p),
                                                   ctypes.POINTER(wintypes.DWORD)]
        dll.SimConnect_EnumerateInputEvents.argtypes = [wintypes.HANDLE, wintypes.DWORD]
        dll.SimConnect_GetInputEvent.argtypes = [wintypes.HANDLE, wintypes.DWORD, ctypes.c_uint64]
        dll.SimConnect_SetInputEvent.argtypes = [wintypes.HANDLE, ctypes.c_uint64, wintypes.DWORD, ctypes.c_void_p]
        dll.SimConnect_Close.argtypes = [wintypes.HANDLE]
        r = dll.SimConnect_Open(ctypes.byref(self.h), b"Fsbot descobrir controles", None, 0, None, 0)
        if r != 0:
            print(f"Não conectei ao simulador (código {r & 0xFFFFFFFF:#x}). Ele está aberto?")
            sys.exit(1)
        self.desconhecidos = {}

    def pacotes(self, tempo):
        """Lê os pacotes que chegarem durante 'tempo' segundos."""
        fim = time.time() + tempo
        while time.time() < fim:
            p, n = ctypes.c_void_p(), wintypes.DWORD()
            if self.dll.SimConnect_GetNextDispatch(self.h, ctypes.byref(p), ctypes.byref(n)) == 0 and p.value:
                dados = ctypes.string_at(p.value, n.value)
                yield struct.unpack_from("<III", dados)[2], dados
            else:
                time.sleep(0.01)

    def listar(self):
        self.dll.SimConnect_EnumerateInputEvents(self.h, 1)
        eventos, completo = {}, False
        for ident, d in self.pacotes(8):
            if ident == RECV_ENUMERATE_INPUT_EVENTS:
                _, tamanho, numero, total = struct.unpack_from("<IIII", d, 12)
                for i in range(tamanho):
                    base = 28 + i * TAM_DESCRITOR
                    nome = d[base:base + 64].split(b"\0")[0].decode("utf-8", "replace")
                    h, tipo = struct.unpack_from("<QI", d, base + 64)
                    eventos[h] = (nome, tipo)
                if numero + 1 >= total:
                    completo = True
                    break
            elif ident == RECV_EXCEPTION:
                print("   aviso: o simulador recusou um pedido:", struct.unpack_from("<III", d, 12))
            elif ident not in (RECV_OPEN,):
                self.desconhecidos[ident] = len(d)
        if not completo and not eventos:
            print("O simulador não mandou a lista de controles.", self.desconhecidos or "")
        return eventos

    def foto(self, eventos):
        hashes = list(eventos)
        for i, h in enumerate(hashes):
            self.dll.SimConnect_GetInputEvent(self.h, 1000 + i, h)
        valores = {}
        for ident, d in self.pacotes(4):
            if ident == RECV_GET_INPUT_EVENT:
                req, tipo = struct.unpack_from("<II", d, 12)
                h = hashes[req - 1000] if 0 <= req - 1000 < len(hashes) else None
                if h is None:
                    continue
                if tipo == 0 and len(d) >= 28:
                    valores[h] = round(struct.unpack_from("<d", d, 20)[0], 4)
                else:
                    valores[h] = d[20:].split(b"\0")[0].decode("utf-8", "replace")
                if len(valores) >= len(hashes):
                    break
            elif ident not in (RECV_EXCEPTION, RECV_OPEN):
                self.desconhecidos[ident] = len(d)
        return valores

    def fechar(self):
        self.dll.SimConnect_Close(self.h)


def main():
    dll, caminho = carregar_dll()
    print("SimConnect.dll:", caminho)
    c = Conexao(dll)
    eventos = c.listar()
    print(f"\n{len(eventos)} controles internos neste avião.")
    if not eventos:
        print("Nada a comparar. Pacotes recebidos:", c.desconhecidos)
        c.fechar()
        return
    interessantes = sorted(n for n, _ in eventos.values()
                           if any(p in n.upper() for p in ("BRAKE", "SPOILER", "SPLR", "GND", "THROTTLE", "THRUST")))
    print("Com BRAKE/SPOILER/THROTTLE no nome:", ", ".join(interessantes) or "nenhum")
    resumo = [f"controles: {len(eventos)}", "candidatos: " + (", ".join(interessantes) or "-")]
    while True:
        print("\nTirando a foto dos valores...")
        antes = c.foto(eventos)
        print(f"   {len(antes)} valores lidos.")
        o_que = input("Agora mexa em UM controle na cabine (ex.: autobrake), volte aqui e escreva o que\n"
                      "você mexeu (ou só Enter; 'q' para sair): ").strip()
        if o_que.lower() == "q":
            break
        depois = c.foto(eventos)
        mudou = [(eventos[h][0], antes.get(h), depois.get(h)) for h in eventos
                 if h in antes and h in depois and antes[h] != depois[h]]
        if mudou:
            for nome, a, b in mudou:
                print(f"   MUDOU: {nome}: {a} -> {b}")
        else:
            print("   Nada mudou nos controles internos.")
        resumo.append(f"[{o_que or 'teste'}] " + ("; ".join(f"{n}: {a}->{b}" for n, a, b in mudou) or "nada mudou"))
    print("\n===== RESUMO (copie e mande no chat) =====")
    for linha in resumo:
        print(linha)
    if c.desconhecidos:
        print("pacotes não reconhecidos:", c.desconhecidos)
    c.fechar()


if __name__ == "__main__":
    main()
