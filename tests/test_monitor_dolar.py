from datetime import datetime
from zoneinfo import ZoneInfo
import sys
from pathlib import Path
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))
from monitor_dolar import quote_from_html

NOW = datetime(2026, 12, 3, 10, 12, tzinfo=ZoneInfo("America/Lima"))


def html(rate="3.380", status="MERCADO ABIERTO", time="10:09"):
    return f"""<html><body>
    <h1>El dólar hoy en Perú</h1>
    <p>jueves, 3 de diciembre de 2026 · Lima</p>
    <div>{status}</div>
    <p>Actualizado a las {time} (hora de Lima)</p>
    <table><thead><tr><th>Casa de cambio</th><th>Compra</th><th>Venta</th></tr></thead>
    <tbody><tr><td>Cambio Digital</td><td>3.300</td><td>{rate}</td></tr>
    <tr><td>Rextie</td><td>3.450</td><td>3.500</td></tr></tbody></table>
    </body></html>"""


class MonitorDolarTests(unittest.TestCase):
    def test_venta_no_compra(self):
        quote = quote_from_html(html(), NOW)
        self.assertEqual(quote["venta"], "3.380")
        self.assertEqual(quote["casa"], "Cambio Digital")
        self.assertTrue(quote["vigente"])

    def test_mejor_venta(self):
        quote = quote_from_html(html(rate="3.379"), NOW)
        self.assertEqual(quote["venta"], "3.379")

    def test_no_alertar_fuera_de_mercado(self):
        quote = quote_from_html(html(status="MERCADO CERRADO"), NOW)
        self.assertFalse(quote["vigente"])

    def test_no_alertar_con_dato_antiguo(self):
        quote = quote_from_html(html(rate="3.375", time="07:30"), NOW)
        self.assertFalse(quote["vigente"])

    def test_no_alertar_fecha_anterior(self):
        quote = quote_from_html(html().replace("3 de diciembre", "2 de diciembre"), NOW)
        self.assertFalse(quote["vigente"])


if __name__ == "__main__":
    unittest.main()
