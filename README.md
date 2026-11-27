# Diagnóstico de rede GPON (análise da PON pela OLT)

Ferramenta em Python que lê a lista de ONTs exportada da OLT e diz **onde está o problema** na rede FTTH: no tronco, numa CTO ou no drop do cliente. No fim, gera as **ordens de serviço por prioridade**, com a ação de campo para cada uma.

A ideia vem do dia a dia como técnico de fibra: quando um cliente cai, a primeira pergunta é "é só ele ou a caixa toda?". O programa faz esse cruzamento para todas as ONTs de uma vez.

## Como ele raciocina

| O que aparece na OLT | Diagnóstico | Prioridade |
|---|---|---|
| Todas as ONTs da porta PON em **LOS** no mesmo minuto | Rompimento no **tronco** (OLT → splitter primário) | P1 |
| Todas as ONTs de uma **CTO** em LOS juntas | Falha na **CTO** (splitter secundário, emenda, ramal) | P1 |
| ONTs de uma CTO com sinal ruim parecido | **Atenuação comum** na CTO (conector sujo, emenda ruim) | P2 |
| Uma ONT ruim, vizinhas da mesma CTO boas | **Drop ou conector** do cliente | P2 |
| ONT recebendo acima de −8 dBm | Sinal forte demais (sem splitter / falta atenuador) | P2 |
| Laser da ONT fora de 0,5 a 5 dBm | Trocar a ONT | P2 |
| Rx entre −25 e −27 dBm | No limite, fazer preventiva | P3 |
| Queda por **dying gasp** | Falta de energia no cliente, **não é fibra** | P3 |

Além dos limites fixos (classe B+), ele calcula o **Rx esperado** de cada ONT pelo link budget (potência da OLT − fibra − splitters − conectores) e compara com o medido. Assim pega uma CTO inteira com 5 dB a mais de perda mesmo que cada ONT, sozinha, ainda esteja "dentro da faixa".

## Formato do arquivo

CSV separado por `;`, uma linha por ONT (o `exemplo_olt.csv` tem 24 ONTs em 4 portas, com um caso de cada tipo):

```
porta;ont_id;serial;cliente;cto;status;rx_dbm;tx_dbm;distancia_m;ultima_queda;motivo_queda
0/1/0;1;ONT0A1B0001;CLI-1001;CTO-01;online;-19.8;2.3;1850;;
0/1/2;1;ONT0A1B0201;CLI-1201;CTO-21;offline;;;3100;2026-11-27 14:02:10;LOS
```

Os dados do exemplo são fictícios. Com uma OLT real, basta exportar a lista de ONTs (status, potência óptica, distância e último motivo de queda) e ajustar as colunas.

## Como usar

Precisa só do Python 3.10 ou mais novo, sem bibliotecas extras.

```bash
python diagnostico_pon.py exemplo_olt.csv
```

```
Diagnóstico de exemplo_olt.csv: 24 ONTs, 14 online, 10 offline

PON 0/1/0    5/6  online   Rx médio  -22.1 dBm  pior  -28.4 dBm
PON 0/1/1    7/7  online   Rx médio  -23.5 dBm  pior  -26.3 dBm
PON 0/1/2    0/5  online   sem leitura de Rx
PON 0/1/3    2/6  online   Rx médio  -13.3 dBm  pior  -20.1 dBm

Ordens de serviço sugeridas (8):
[P1] PON 0/1/2 - Rompimento provável no tronco: 5 ONTs em LOS desde 14:02
       Ação: Medir com OTDR a partir da OLT até o splitter primário; conferir DIO e cordão na OLT.
[P1] PON 0/1/3 - Falha na CTO-31: 3 ONTs em LOS juntas
       Ação: Ir à CTO-31: verificar splitter secundário, emenda de entrada e ramal até a caixa.
[P2] PON 0/1/1 - Atenuação comum na CTO-11: 4 de 4 ONTs com ~5.4 dB acima do previsto
       Ação: Limpar e medir conectores do splitter da CTO-11; conferir emenda de entrada com power meter/OTDR.
[P2] PON 0/1/0 - 0/1/0:5 (CLI-1005, CTO-02): sinal crítico (-28.4 dBm)
       Ação: Limpar/refazer conectores e medir o drop; trocar drop se a perda continuar.
...
[P3] PON 0/1/0 - 0/1/0:3 (CLI-1003, CTO-01) offline por falta de energia (dying gasp)
       Ação: Não é fibra: contatar o cliente para verificar tomada/fonte da ONT.
```

Para gravar o diagnóstico de cada ONT (com Rx esperado e excesso de perda) em planilha:

```bash
python diagnostico_pon.py exemplo_olt.csv --csv diagnostico.csv
```

Opções do link budget: `--tx-olt` (dBm, padrão 3), `--perda-splitters` (dB, padrão 21 = 1:8 + 1:8) e `--perda-conectores` (dB, padrão 2).

## Testes

```bash
python -m unittest -v
```

## O que pratiquei

- Topologia GPON: OLT, tronco, splitters em cascata, CTO, drop, ONT
- Leitura de alarmes da OLT (LOS, dying gasp) e faixas de potência da classe B+
- Link budget aplicado para achar perda acima do normal
- Python com `csv`, `dataclasses`, agrupamento de dados e testes com `unittest`

Complementa a [calculadora de enlace GPON](https://github.com/ZayaConor/calculadora-enlace-gpon): lá eu projeto o enlace, aqui eu diagnostico a rede em operação.
