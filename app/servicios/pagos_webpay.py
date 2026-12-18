"""Pagos con Webpay Plus: lo que responde Transbank se aplica como un evento de pago más."""
import psycopg
from psycopg.rows import dict_row

from app.integraciones import webpay


def pago_por_token(token):
    """Pago de Transbank con su número de pedido, o None. Conexión corta, sin bloqueos."""
    with psycopg.connect(row_factory=dict_row) as conn:
        return conn.execute("""SELECT pa.id,pa.pedido_id,pa.monto_clp,pa.estado,pa.url_retorno,
            pa.sesion_externa_id,p.numero FROM salvabolsa.pagos pa
            JOIN salvabolsa.pedidos p ON p.id=pa.pedido_id
            WHERE pa.proveedor=%s AND pa.sesion_externa_id=%s""", (webpay.TRANSBANK, token)).fetchone()
