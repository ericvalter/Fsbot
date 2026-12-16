# Piloto auxiliar para o Microsoft Flight Simulator

Script em Python que se conecta ao MSFS (2020/2024) pelo SimConnect e:

- **Acelera a simulação conforme a estabilidade do avião**: sobe por etapas
  (1x → 2x → 4x → 8x → 16x) enquanto o avião está estável e cai direto para 2x
  quando ele começa a oscilar. Estabilidade é medida pela *velocidade* de mudança
  do bank, do pitch e da VS — curvas e subidas firmes não desaceleram.
- **Mantém o HDG no curso da rota** (para voar com o AP em modo HDG): HDG = CRS +
  interceptação − deriva do vento, girando o knob de HDG (`HEADING_BUG_INC/DEC`).
- **Reduz a taxa perto de cada waypoint** para a curva acontecer na hora certa.
- **A 30 NM do destino** desce para 1x, traz o simulador para a frente e aperta ESC.
- **ESC do jogador** desce para 1x e para a aceleração.
- **Janela de ajustes** (Tkinter) para mudar os limites durante o voo, com os valores
  medidos ao vivo, botões *Salvar*, *Restaurar padrão*, *Testar ESC* e *Despausar*.

Taxa máxima por avião: Cessna 172 = 16x, A400M = 8x, demais = 8x
(`TAXA_MAXIMA_POR_AVIAO`).

## Requisitos

- Windows, com o Microsoft Flight Simulator aberto e em voo
- Python 3
- `pip install SimConnect`
- Opcional: `pip install keyboard` (atalho Ctrl+Shift+P e ESC do jogador com o
  simulador em foco; pode exigir o terminal como administrador)

## Uso

```
python piloto_auxiliar_msfs.py
```

Teclas no terminal: **P** pausa/retoma a aceleração, **D** despausa o simulador,
**Ctrl+C** sai.

Os ajustes salvos na janela ficam em `ajustes_piloto.json`, na mesma pasta.

## Ferramentas (`ferramentas/`)

Scripts usados durante o desenvolvimento:

| Arquivo | Para que serve |
|---|---|
| `teste_conexao_msfs.py` | Testa a conexão e mostra as leituras ao vivo, sem mexer em nada |
| `diagnostico_hdg.py` / `diagnostico_hdg2.py` | Descobrem qual comando de HDG o avião aceita |
| `sincronizar_hdg_crs.py` | Versão antiga: só sincroniza HDG = CRS |
| `acelerador_msfs.py` | Primeira versão do acelerador |
