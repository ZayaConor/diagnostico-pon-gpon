"""Diagnóstico de rede GPON a partir da lista de ONTs exportada da OLT.

Lê um CSV com o estado de cada ONT (porta PON, CTO, status, potências,
distância e motivo da última queda) e aponta ONDE está o problema,
cruzando as ONTs entre si, como um técnico faria olhando a OLT:

* todas as ONTs da porta em LOS ao mesmo tempo -> rompimento no tronco
* todas as ONTs de uma CTO em LOS              -> falha na CTO / ramal
* ONTs de uma CTO com sinal ruim parecido       -> atenuação comum na CTO
* só uma ONT ruim, vizinhas boas                -> drop ou conector do cliente
* dying gasp                                   -> falta de energia, não é fibra

Também compara a potência recebida com a esperada pelo link budget
(distância + splitters + conectores) para achar perda acima do normal.

Uso:
    python diagnostico_pon.py exemplo_olt.csv
    python diagnostico_pon.py exemplo_olt.csv --perda-splitters 21 --csv diagnostico.csv
"""

from __future__ import annotations

import argparse
import csv
import statistics
from collections import defaultdict
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path

# Faixa de recepção da ONT (classe B+)
RX_SOBRECARGA = -8.0
RX_ATENCAO = -25.0
RX_CRITICO = -27.0
# Faixa normal do laser de upstream da ONT
TX_MIN, TX_MAX = 0.5, 5.0
ALCANCE_MAX_M = 20000
JANELA_QUEDA_S = 120  # quedas dentro dessa janela contam como simultâneas
EXCESSO_PERDA_DB = 3.0

COLUNAS = ["porta", "ont_id", "serial", "cliente", "cto", "status", "rx_dbm", "tx_dbm", "distancia_m", "ultima_queda", "motivo_queda"]


@dataclass
class Ont:
    porta: str
    ont_id: int
    serial: str
    cliente: str
    cto: str
    online: bool
    rx_dbm: float | None
    tx_dbm: float | None
    distancia_m: int | None
    ultima_queda: datetime | None
    motivo_queda: str
    diagnostico: list[str] = field(default_factory=list)

    @property
    def nome(self) -> str:
        return f"{self.porta}:{self.ont_id} ({self.cliente}, {self.cto})"


@dataclass
class Parametros:
    tx_olt_dbm: float = 3.0
    atenuacao_db_km: float = 0.25  # 1490 nm, downstream
    perda_splitters_db: float = 21.0  # 1:8 + 1:8
    perda_conectores_db: float = 2.0  # 4 conectores SC/APC


@dataclass
class OrdemServico:
    prioridade: int  # 1 = vários clientes, 2 = cliente sem serviço/crítico, 3 = preventiva
    porta: str
    titulo: str
    acao: str

    def __str__(self) -> str:
        return f"[P{self.prioridade}] PON {self.porta} - {self.titulo}\n       Ação: {self.acao}"


def _numero(texto: str, tipo=float):
    texto = (texto or "").strip().replace(",", ".")
    return tipo(float(texto)) if texto else None


def ler_csv(caminho: Path) -> list[Ont]:
    with caminho.open(encoding="utf-8-sig", newline="") as arquivo:
        leitor = csv.DictReader(arquivo, delimiter=";")
        faltando = set(COLUNAS) - set(leitor.fieldnames or [])
        if faltando:
            raise ValueError(f"colunas faltando no CSV: {', '.join(sorted(faltando))}")
        onts = []
        for n, linha in enumerate(leitor, start=2):
            try:
                queda = linha["ultima_queda"].strip()
                onts.append(
                    Ont(
                        porta=linha["porta"].strip(),
                        ont_id=int(linha["ont_id"]),
                        serial=linha["serial"].strip(),
                        cliente=linha["cliente"].strip(),
                        cto=linha["cto"].strip(),
                        online=linha["status"].strip().lower() == "online",
                        rx_dbm=_numero(linha["rx_dbm"]),
                        tx_dbm=_numero(linha["tx_dbm"]),
                        distancia_m=_numero(linha["distancia_m"], int),
                        ultima_queda=datetime.strptime(queda, "%Y-%m-%d %H:%M:%S") if queda else None,
                        motivo_queda=linha["motivo_queda"].strip().upper(),
                    )
                )
            except (ValueError, KeyError) as erro:
                raise ValueError(f"linha {n} inválida: {erro}") from erro
    return onts


def rx_esperado(distancia_m: int, p: Parametros) -> float:
    perda = distancia_m / 1000 * p.atenuacao_db_km + p.perda_splitters_db + p.perda_conectores_db
    return p.tx_olt_dbm - perda


def excesso_perda(ont: Ont, p: Parametros) -> float | None:
    """Quantos dB a ONT recebe a menos do que o previsto pelo link budget."""
    if ont.rx_dbm is None or ont.distancia_m is None:
        return None
    return rx_esperado(ont.distancia_m, p) - ont.rx_dbm


def _simultaneas(onts: list[Ont]) -> bool:
    horarios = [o.ultima_queda for o in onts if o.ultima_queda]
    if len(horarios) < len(onts):
        return False
    return (max(horarios) - min(horarios)).total_seconds() <= JANELA_QUEDA_S


def _em_los(ont: Ont) -> bool:
    return not ont.online and ont.motivo_queda == "LOS"


def diagnosticar(onts: list[Ont], p: Parametros | None = None) -> list[OrdemServico]:
    p = p or Parametros()
    ordens: list[OrdemServico] = []
    por_porta: dict[str, list[Ont]] = defaultdict(list)
    for ont in onts:
        por_porta[ont.porta].append(ont)

    for porta, lista in sorted(por_porta.items()):
        explicadas: set[int] = set()

        # 1) Tronco: todas as ONTs da porta em LOS ao mesmo tempo.
        if len(lista) >= 2 and all(_em_los(o) for o in lista) and _simultaneas(lista):
            hora = min(o.ultima_queda for o in lista).strftime("%H:%M")
            ordens.append(OrdemServico(1, porta, f"Rompimento provável no tronco: {len(lista)} ONTs em LOS desde {hora}",
                                       "Medir com OTDR a partir da OLT até o splitter primário; conferir DIO e cordão na OLT."))
            for o in lista:
                o.diagnostico.append("LOS em toda a porta (tronco)")
            continue

        por_cto: dict[str, list[Ont]] = defaultdict(list)
        for o in lista:
            por_cto[o.cto].append(o)

        for cto, grupo in sorted(por_cto.items()):
            # 2) CTO: todas as ONTs da caixa em LOS juntas.
            if len(grupo) >= 2 and all(_em_los(o) for o in grupo) and _simultaneas(grupo):
                ordens.append(OrdemServico(1, porta, f"Falha na {cto}: {len(grupo)} ONTs em LOS juntas",
                                           f"Ir à {cto}: verificar splitter secundário, emenda de entrada e ramal até a caixa."))
                for o in grupo:
                    o.diagnostico.append(f"LOS em toda a {cto}")
                    explicadas.add(o.ont_id)
                continue

            # 3) Atenuação comum: maioria das ONTs online da CTO com perda acima do previsto.
            online = [o for o in grupo if o.online and excesso_perda(o, p) is not None]
            altas = [o for o in online if excesso_perda(o, p) > EXCESSO_PERDA_DB]
            if len(online) >= 2 and len(altas) >= max(2, len(online) * 0.75):
                media = statistics.mean(excesso_perda(o, p) for o in altas)
                ordens.append(OrdemServico(2, porta, f"Atenuação comum na {cto}: {len(altas)} de {len(online)} ONTs com ~{media:.1f} dB acima do previsto",
                                           f"Limpar e medir conectores do splitter da {cto}; conferir emenda de entrada com power meter/OTDR."))
                for o in altas:
                    o.diagnostico.append(f"perda alta comum na {cto}")
                    explicadas.add(o.ont_id)

        # 4) Análise individual do que sobrou.
        for o in lista:
            if o.ont_id in explicadas:
                continue
            if not o.online:
                if o.motivo_queda == "DYING-GASP":
                    o.diagnostico.append("sem energia no cliente")
                    ordens.append(OrdemServico(3, porta, f"{o.nome} offline por falta de energia (dying gasp)",
                                               "Não é fibra: contatar o cliente para verificar tomada/fonte da ONT."))
                else:
                    o.diagnostico.append(f"offline ({o.motivo_queda or 'motivo desconhecido'}) só esta ONT")
                    ordens.append(OrdemServico(2, porta, f"{o.nome} offline em {o.motivo_queda or '?'}, vizinhas OK",
                                               "Drop rompido ou conector solto: verificar drop da CTO até a casa e a roseta."))
                continue

            problemas = []
            if o.rx_dbm is not None:
                if o.rx_dbm > RX_SOBRECARGA:
                    problemas.append((2, f"sinal forte demais ({o.rx_dbm:.1f} dBm)", "Instalar atenuador ou conferir se o cliente está ligado na porta certa do splitter."))
                elif o.rx_dbm < RX_CRITICO:
                    problemas.append((2, f"sinal crítico ({o.rx_dbm:.1f} dBm)", "Limpar/refazer conectores e medir o drop; trocar drop se a perda continuar."))
                elif o.rx_dbm < RX_ATENCAO:
                    problemas.append((3, f"sinal no limite ({o.rx_dbm:.1f} dBm)", "Preventiva: limpar conectores da roseta e da ONT na próxima visita."))
            if o.tx_dbm is not None and not TX_MIN <= o.tx_dbm <= TX_MAX:
                problemas.append((2, f"laser da ONT fora da faixa ({o.tx_dbm:.1f} dBm)", "Trocar a ONT."))
            if o.distancia_m is not None and o.distancia_m > ALCANCE_MAX_M:
                problemas.append((3, f"distância {o.distancia_m / 1000:.1f} km acima do alcance GPON", "Rever cadastro da ONT ou a rota da fibra."))
            for prioridade, titulo, acao in problemas:
                o.diagnostico.append(titulo)
                ordens.append(OrdemServico(prioridade, porta, f"{o.nome}: {titulo}", acao))

    for o in onts:
        if not o.diagnostico:
            o.diagnostico.append("OK")
    ordens.sort(key=lambda os_: (os_.prioridade, os_.porta))
    return ordens


def resumo_portas(onts: list[Ont]) -> list[str]:
    linhas = []
    por_porta: dict[str, list[Ont]] = defaultdict(list)
    for ont in onts:
        por_porta[ont.porta].append(ont)
    for porta, lista in sorted(por_porta.items()):
        online = [o for o in lista if o.online]
        rx = [o.rx_dbm for o in online if o.rx_dbm is not None]
        media = f"Rx médio {statistics.mean(rx):6.1f} dBm  pior {min(rx):6.1f} dBm" if rx else "sem leitura de Rx"
        linhas.append(f"PON {porta:<7} {len(online):>2}/{len(lista):<2} online   {media}")
    return linhas


def gravar_csv(onts: list[Ont], caminho: Path, p: Parametros) -> None:
    with caminho.open("w", newline="", encoding="utf-8") as arquivo:
        gravador = csv.writer(arquivo, delimiter=";")
        gravador.writerow(["porta", "ont_id", "cliente", "cto", "status", "rx_dbm", "rx_esperado_dbm", "excesso_db", "diagnostico"])
        for o in onts:
            esperado = rx_esperado(o.distancia_m, p) if o.distancia_m is not None else None
            excesso = excesso_perda(o, p)
            gravador.writerow([
                o.porta, o.ont_id, o.cliente, o.cto, "online" if o.online else "offline",
                "" if o.rx_dbm is None else f"{o.rx_dbm:.1f}",
                "" if esperado is None else f"{esperado:.1f}",
                "" if excesso is None else f"{excesso:.1f}",
                "; ".join(o.diagnostico),
            ])


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Diagnóstico de rede GPON a partir da exportação da OLT.")
    parser.add_argument("arquivo", type=Path, help="CSV exportado da OLT (separado por ';')")
    parser.add_argument("--tx-olt", type=float, default=3.0, help="potência do laser da OLT em dBm")
    parser.add_argument("--perda-splitters", type=float, default=21.0, help="perda total dos splitters em dB (1:8+1:8 = 21)")
    parser.add_argument("--perda-conectores", type=float, default=2.0, help="perda total de conectores em dB")
    parser.add_argument("--csv", type=Path, default=None, help="grava o diagnóstico por ONT neste arquivo")
    args = parser.parse_args(argv)

    p = Parametros(tx_olt_dbm=args.tx_olt, perda_splitters_db=args.perda_splitters, perda_conectores_db=args.perda_conectores)
    try:
        onts = ler_csv(args.arquivo)
    except (OSError, ValueError) as erro:
        parser.error(str(erro))
    ordens = diagnosticar(onts, p)

    online = sum(o.online for o in onts)
    print(f"Diagnóstico de {args.arquivo.name}: {len(onts)} ONTs, {online} online, {len(onts) - online} offline\n")
    print("\n".join(resumo_portas(onts)))
    print(f"\nOrdens de serviço sugeridas ({len(ordens)}):")
    for ordem in ordens:
        print(ordem)
    if not ordens:
        print("Nenhum problema encontrado.")
    if args.csv:
        gravar_csv(onts, args.csv, p)
        print(f"\nDiagnóstico por ONT gravado em {args.csv}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
