from datetime import datetime
from pathlib import Path
from zoneinfo import ZoneInfo
import sys
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from monitor_dolar import quote_from_html, format_quote

NOW = datetime(2026, 12, 3, 18, 15, tzinfo=ZoneInfo("America/Lima"))


def html(dh="3.473", tc="3.479", dh_when="03/12/2026 17:57",
         tc_when="03/12/2026 18:02", other="3.100"):
    return f"""<html><body><h2>Casas de cambio</h2>
    <table>
    <thead><tr><th>Casa de cambio</th><th>Compra (S/)</th>
    <th>Venta (S/)</th><th>Actualizado (hora de Lima)</th></tr></thead>
    <tbody>
    <tr><td>Dollar House</td><td>3.468</td><td>{dh}</td><td>{dh_when}</td></tr>
    <tr><td>Tu Cambista</td><td>3.458</td><td>{tc}</td><td>{tc_when}</td></tr>
    <tr><td>Empresa no autorizada</td><td>3.000</td><td>{other}</td><td>{tc_when}</td></tr>
    </tbody></table></body></html>"""


class MonitorDolarTests(unittest.TestCase):
    def test_solo_casas_de_confianza_y_columna_venta(self):
        quote = quote_from_html(html(), NOW)
        self.assertTrue(quote["vigente"])
        self.assertEqual(quote["casa"], "Dollar House")
        self.assertEqual(quote["venta"], "3.473")
        self.assertEqual(len(quote["cotizaciones"]), 2)
        self.assertIn("TuCambista", [x["nombre"] for x in quote["cotizaciones"]])

    def test_objetivo_en_tucambista(self):
        quote = quote_from_html(html(tc="3.380"), NOW)
        self.assertEqual(quote["casa"], "TuCambista")
        self.assertEqual(quote["venta"], "3.380")
        self.assertIn("TuCambista", format_quote(quote, alert=True))

    def test_se_excluyen_otros_precios_mas_baratos(self):
        quote = quote_from_html(html(other="2.999"), NOW)
        self.assertEqual(quote["venta"], "3.473")

    def test_dato_antiguo_no_provoca_alerta(self):
        quote = quote_from_html(html(
            dh="3.370", dh_when="02/12/2026 17:57", tc="3.479",
        ), NOW)
        self.assertEqual(quote["casa"], "TuCambista")
        self.assertEqual(quote["venta"], "3.479")
        self.assertTrue(quote["vigente"])

    def test_ambos_datos_antiguos_no_alerta(self):
        quote = quote_from_html(html(
            dh="3.370", tc="3.380", dh_when="02/12/2026 17:57",
            tc_when="02/12/2026 18:00",
        ), NOW)
        self.assertFalse(quote["vigente"])

    def test_no_hay_tabla_de_venta(self):
        with self.assertRaises(ValueError):
            quote_from_html("<html>sin tabla</html>", NOW)

    def test_no_se_confunde_money_house(self):
        h = html().replace("Dollar House", "Money House")
        quote = quote_from_html(h, NOW)
        self.assertEqual(quote["casa"], "TuCambista")


if __name__ == "__main__":
    unittest.main()
