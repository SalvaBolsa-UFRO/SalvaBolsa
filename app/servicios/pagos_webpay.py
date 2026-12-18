"""Pagos con Webpay Plus: lo que responde Transbank se aplica como un evento de pago más."""
from datetime import datetime
import logging

import psycopg
from psycopg.rows import dict_row

from app.integraciones import webpay
from app.nucleo.errores import ErrorAPI
from . import eventos_pago, reloj

logger = logging.getLogger(__name__)


def pago_por_token(token):
    """Pago de Transbank con su número de pedido, o None. Conexión corta, sin bloqueos."""
    with psycopg.connect(row_factory=dict_row) as conn:
        return conn.execute("""SELECT pa.id,pa.pedido_id,pa.monto_clp,pa.estado,pa.url_retorno,
            pa.sesion_externa_id,p.numero FROM salvabolsa.pagos pa
            JOIN salvabolsa.pedidos p ON p.id=pa.pedido_id
            WHERE pa.proveedor=%s AND pa.sesion_externa_id=%s""", (webpay.TRANSBANK, token)).fetchone()


def evento(pago, tipo, *, event_id, monto, transaccion=None, motivo=None):
    return eventos_pago.WebhookEventoPago(
        eventId=event_id, tipo=tipo, ocurridoEn=datetime.now(reloj.SANTIAGO),
        sesionPagoId=pago['sesion_externa_id'], numeroPedido=pago['numero'], monto=monto, moneda='CLP',
        transaccionId=transaccion, motivoRechazo=motivo)


def aplicar(pago, resultado, event_id):
    """Pasa el resultado por la misma lógica que los eventos firmados: idempotente por event_id."""
    if resultado.estado == 'APROBADO':
        datos = evento(pago, 'PAGO_APROBADO', event_id=event_id, monto=resultado.monto,
                       transaccion=resultado.orden_compra)
    elif resultado.estado == 'RECHAZADO':
        datos = evento(pago, 'PAGO_RECHAZADO', event_id=event_id, monto=pago['monto_clp'],
                       motivo=resultado.detalle)
    else:
        # INICIADO o SIN_RESPUESTA: el pago sigue pendiente y la conciliación lo resolverá.
        return None
    try:
        return eventos_pago.procesar(datos, proveedor=webpay.TRANSBANK)
    except ErrorAPI as exc:
        # Por ejemplo, un monto distinto al del pago: no se aplica y queda registrado.
        logger.error('Webpay: no se aplicó el resultado del pago %s (%s).', pago['id'], exc.codigo)
        return None


def invalida():
    return ErrorAPI(400, 'VALIDACION_ESQUEMA', 'La vuelta desde Webpay no es válida.')


def retorno(parametros):
    """Vuelta del navegador desde Webpay. Devuelve la URL a la que se manda al vecino."""
    token = parametros.get('token_ws')
    if set(parametros) != {'token_ws'} or not webpay.TOKEN.fullmatch(token):
        raise invalida()
    pago = pago_por_token(token)
    if pago is None:
        raise ErrorAPI(404, 'RECURSO_NO_ENCONTRADO', 'No se encontró el pago.')
    if pago['estado'] != 'APROBADO':
        try:
            # Llamada a Transbank fuera de toda transacción de la base de datos.
            aplicar(pago, webpay.confirmar(token), 'tbk:' + token)
        except Exception:
            # El vecino vuelve igual: el resultado se reconsulta en la conciliación.
            logger.error('Webpay: falló la confirmación del pago %s.', pago['id'])
    return pago['url_retorno']
