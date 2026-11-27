import tempfile
import unittest
from datetime import datetime, timedelta
from pathlib import Path

from diagnostico_pon import Ont, Parametros, diagnosticar, excesso_perda, gravar_csv, ler_csv, main, rx_esperado

AQUI = Path(__file__).parent
T0 = datetime(2026, 11, 27, 14, 0, 0)


def ont(ont_id, cto="CTO-1", online=True, rx=-20.0, tx=2.0, dist=2000, queda=None, motivo="", porta="0/1/0"):
    return Ont(porta, ont_id, f"SN{ont_id}", f"CLI-{ont_id}", cto, online, rx if online else None,
               tx if online else None, dist, queda, motivo)


def titulos(ordens):
    return [o.titulo for o in ordens]


class TestLinkBudget(unittest.TestCase):
    def test_rx_esperado(self):
        # 3 dBm - (2 km * 0.25 + 21 + 2) = -20.5 dBm
        self.assertAlmostEqual(rx_esperado(2000, Parametros()), -20.5)

    def test_excesso(self):
        self.assertAlmostEqual(excesso_perda(ont(1, rx=-25.5), Parametros()), 5.0)
        self.assertIsNone(excesso_perda(ont(1, online=False), Parametros()))


class TestDiagnostico(unittest.TestCase):
    def test_tudo_ok_nao_gera_ordem(self):
        onts = [ont(i) for i in range(1, 5)]
        self.assertEqual(diagnosticar(onts), [])
        self.assertTrue(all(o.diagnostico == ["OK"] for o in onts))

    def test_porta_inteira_em_los_simultaneo_e_tronco(self):
        onts = [ont(i, cto=f"CTO-{i % 2}", online=False, queda=T0 + timedelta(seconds=i), motivo="LOS") for i in range(1, 6)]
        ordens = diagnosticar(onts)
        self.assertEqual(len(ordens), 1)
        self.assertEqual(ordens[0].prioridade, 1)
        self.assertIn("tronco", ordens[0].titulo)

    def test_los_em_horarios_diferentes_nao_e_tronco(self):
        onts = [ont(1, online=False, queda=T0, motivo="LOS"), ont(2, online=False, queda=T0 + timedelta(hours=3), motivo="LOS")]
        ordens = diagnosticar(onts)
        self.assertFalse(any("tronco" in t for t in titulos(ordens)))
        self.assertEqual(len(ordens), 2)

    def test_cto_inteira_em_los(self):
        onts = [ont(1, "CTO-A", online=False, queda=T0, motivo="LOS"),
                ont(2, "CTO-A", online=False, queda=T0, motivo="LOS"),
                ont(3, "CTO-B")]
        ordens = diagnosticar(onts)
        self.assertEqual(titulos(ordens), ["Falha na CTO-A: 2 ONTs em LOS juntas"])

    def test_atenuacao_comum_na_cto(self):
        onts = [ont(1, "CTO-A", rx=-26.0), ont(2, "CTO-A", rx=-25.9), ont(3, "CTO-A", rx=-26.2), ont(4, "CTO-B", rx=-20.3)]
        ordens = diagnosticar(onts)
        self.assertEqual(len(ordens), 1)
        self.assertIn("Atenuação comum na CTO-A", ordens[0].titulo)

    def test_uma_ont_ruim_com_vizinhas_boas_e_drop(self):
        onts = [ont(1, rx=-28.5), ont(2), ont(3)]
        ordens = diagnosticar(onts)
        self.assertEqual(len(ordens), 1)
        self.assertIn("sinal crítico", ordens[0].titulo)

    def test_dying_gasp_nao_e_fibra(self):
        ordens = diagnosticar([ont(1, online=False, queda=T0, motivo="DYING-GASP"), ont(2)])
        self.assertEqual(ordens[0].prioridade, 3)
        self.assertIn("energia", ordens[0].titulo)

    def test_sobrecarga_laser_e_distancia(self):
        ordens = diagnosticar([ont(1, rx=-6.0), ont(2, tx=6.5), ont(3, dist=21000, rx=-26.0)])
        texto = " | ".join(titulos(ordens))
        self.assertIn("forte demais", texto)
        self.assertIn("laser", texto)
        self.assertIn("alcance", texto)

    def test_ordens_ordenadas_por_prioridade(self):
        onts = [ont(1, online=False, queda=T0, motivo="DYING-GASP", porta="0/1/0"),
                ont(2, porta="0/1/0"),
                ont(1, online=False, queda=T0, motivo="LOS", porta="0/1/1"),
                ont(2, online=False, queda=T0, motivo="LOS", porta="0/1/1")]
        self.assertEqual([o.prioridade for o in diagnosticar(onts)], [1, 3])


class TestArquivo(unittest.TestCase):
    def test_exemplo_completo(self):
        onts = ler_csv(AQUI / "exemplo_olt.csv")
        self.assertEqual(len(onts), 24)
        ordens = diagnosticar(onts)
        texto = " | ".join(titulos(ordens))
        for esperado in ["tronco", "Falha na CTO-31", "Atenuação comum na CTO-11", "sinal crítico", "laser", "forte demais", "dying gasp", "vizinhas OK"]:
            self.assertIn(esperado, texto)
        self.assertEqual(len(ordens), 8)

    def test_csv_sem_coluna(self):
        with tempfile.TemporaryDirectory() as pasta:
            arquivo = Path(pasta) / "ruim.csv"
            arquivo.write_text("porta;ont_id\n0/1/0;1\n", encoding="utf-8")
            with self.assertRaises(ValueError):
                ler_csv(arquivo)

    def test_gravar_csv_e_linha_de_comando(self):
        with tempfile.TemporaryDirectory() as pasta:
            saida = Path(pasta) / "diag.csv"
            self.assertEqual(main([str(AQUI / "exemplo_olt.csv"), "--csv", str(saida)]), 0)
            linhas = saida.read_text(encoding="utf-8").splitlines()
            self.assertEqual(len(linhas), 25)
            self.assertIn("perda alta comum na CTO-11", saida.read_text(encoding="utf-8"))


if __name__ == "__main__":
    unittest.main()
