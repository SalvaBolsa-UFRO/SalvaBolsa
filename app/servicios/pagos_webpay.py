"""Pagos con Webpay Plus: lo que responde Transbank se aplica como un evento de pago más."""
from datetime import datetime, timedelta
import logging
import time
from uuid import UUID

import psycopg
from psycopg.rows import dict_row

from app.integraciones import webpay
from app.nucleo.errores import ErrorAPI
from . import eventos_pago, reloj

logger = logging.getLogger(__name__)


CONSULTA = """SELECT pa.id,pa.pedido_id,pa.monto_clp,pa.estado,pa.url_retorno,
    pa.sesion_externa_id,p.numero FROM salvabolsa.pagos pa
    JOIN salvabolsa.pedidos p ON p.id=pa.pedido_id WHERE pa.proveedor=%s AND """


def pago_por_token(token):
    """Pago de Transbank con su número de pedido, o None. Conexión corta, sin bloqueos."""
    with psycopg.connect(row_factory=dict_row) as conn:
        return conn.execute(CONSULTA + 'pa.sesion_externa_id=%s', (webpay.TRANSBANK, token)).fetchone()


def pago_por_id(pago_id):
    with psycopg.connect(row_factory=dict_row) as conn:
        return conn.execute(CONSULTA + 'pa.id=%s', (webpay.TRANSBANK, pago_id)).fetchone()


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


def vencer(pago):
    """Formulario expirado sin pagar. Si después Transbank aprueba, la lógica de pago tardío lo resuelve."""
    return eventos_pago.procesar(evento(pago, 'SESION_VENCIDA', event_id=f"tbk-vencida:{pago['id']}",
                                        monto=pago['monto_clp']), proveedor=webpay.TRANSBANK)


def invalida():
    return ErrorAPI(400, 'VALIDACION_ESQUEMA', 'La vuelta desde Webpay no es válida.')


def sin_fallar(pago, accion):
    """El vecino vuelve aunque falle Transbank o la base: la conciliación reconsulta el pago."""
    try:
        accion()
    except Exception:
        logger.error('Webpay: no se pudo aplicar la vuelta del pago %s.', pago['id'])


def por_token(token):
    if not isinstance(token, str) or not webpay.TOKEN.fullmatch(token):
        raise invalida()
    pago = pago_por_token(token)
    if pago is None:
        raise ErrorAPI(404, 'RECURSO_NO_ENCONTRADO', 'No se encontró el pago.')
    return pago


ANULADO = {'TBK_TOKEN', 'TBK_ORDEN_COMPRA', 'TBK_ID_SESION', 'token_ws'}
# La documentación de Transbank escribe la sesión como TBK_ID_SESION y como TBK_ID_SESSION.
VENCIDO = ({'TBK_ORDEN_COMPRA', 'TBK_ID_SESION'}, {'TBK_ORDEN_COMPRA', 'TBK_ID_SESSION'})


def retorno(parametros):
    """Vuelta del navegador desde Webpay. Devuelve la URL a la que se manda al vecino."""
    claves = set(parametros)
    if 'TBK_TOKEN' in claves and claves <= ANULADO:
        # Anuló en el formulario (o volvió desde la página de error): no se hace commit.
        pago = por_token(parametros['TBK_TOKEN'])
        anulado = webpay.Resultado('RECHAZADO', detalle='ANULADO_EN_WEBPAY')
        sin_fallar(pago, lambda: aplicar(pago, anulado, 'tbk:' + parametros['TBK_TOKEN']))
        return pago['url_retorno']
    if claves == {'token_ws'}:
        token = parametros['token_ws']
        pago = por_token(token)
        # Aprobado o rechazado, el resultado de este token ya es final. Tras una anulación (TBK_TOKEN,
        # sin autenticar) no se hace commit: esa aprobación se ignoraría como evento duplicado.
        if pago['estado'] not in ('APROBADO', 'RECHAZADO'):
            # Llamada a Transbank fuera de toda transacción de la base de datos.
            sin_fallar(pago, lambda: aplicar(pago, webpay.confirmar(token), 'tbk:' + token))
        return pago['url_retorno']
    if claves in VENCIDO:
        # Se agotó el tiempo del formulario: llegan la orden y la sesión (el id del pago), sin token.
        try:
            pago_id = UUID(parametros.get('TBK_ID_SESION') or parametros['TBK_ID_SESSION'])
        except ValueError:
            raise invalida() from None
        pago = pago_por_id(pago_id)
        if (pago is None or not pago['sesion_externa_id']
                or webpay.orden_compra(pago['numero'], pago['id']) != parametros['TBK_ORDEN_COMPRA']):
            raise invalida()
        sin_fallar(pago, lambda: vencer(pago))
        return pago['url_retorno']
    raise invalida()


# Tope de cada ciclo: con Transbank lento, el resto de las tareas del planificador no espera.
PRESUPUESTO = 30


def espera(pago, instante):
    """Próxima consulta de un pago sin resolver: 1/4 de su edad, entre 1 minuto y 6 horas."""
    return instante + min(timedelta(hours=6), max(timedelta(minutes=1), (instante - pago['creado_at']) / 4))


def conciliar(limite=20, *, verificar=None):
    """Pagos que no volvieron de Webpay: después de los 10 min del formulario se resuelven con Transbank.

    El estado de una transacción se puede consultar hasta 7 días después de creada. Un pago que no se
    resuelve (Transbank no responde, monto distinto) se reprograma en su operación de pago y no ocupa
    el lugar de los más nuevos en cada ciclo.
    """
    if type(limite) is not int or limite < 1:
        raise ValueError('Límite inválido.')
    with psycopg.connect(row_factory=dict_row) as conn:
        instante = reloj.ahora(conn)
        candidatos = conn.execute("""SELECT pa.id,pa.pedido_id,pa.monto_clp,pa.estado,pa.url_retorno,
                pa.sesion_externa_id,pa.creado_at,p.numero
            FROM salvabolsa.pagos pa JOIN salvabolsa.pedidos p ON p.id=pa.pedido_id
            JOIN salvabolsa.operaciones_pasarela o ON o.pago_id=pa.id AND o.tipo='PAGO'
            WHERE pa.proveedor=%s AND pa.estado='PENDIENTE' AND pa.sesion_externa_id IS NOT NULL
            AND pa.creado_at <= %s - interval '11 minutes' AND pa.creado_at > %s - interval '7 days'
            AND (o.proximo_intento_at IS NULL OR o.proximo_intento_at <= %s)
            ORDER BY coalesce(o.proximo_intento_at, pa.creado_at),pa.id LIMIT %s""",
            (webpay.TRANSBANK, instante, instante, instante, limite)).fetchall()
    cambiados, inicio = 0, time.monotonic()
    for pago in candidatos:
        if verificar:
            verificar()
        respuesta = None
        try:
            # Commit tardío si pagó sin volver; si no pagó, el estado sigue INITIALIZED y el pago vence.
            resultado = webpay.confirmar(pago['sesion_externa_id'])
            if resultado.estado == 'INICIADO':
                respuesta = vencer(pago)
            else:
                respuesta = aplicar(pago, resultado, 'tbk:' + pago['sesion_externa_id'])
        except Exception:
            logger.error('Webpay: no se pudo conciliar el pago %s.', pago['id'])
        if respuesta and respuesta['resultado'] == 'PROCESADO':
            cambiados += 1
        else:
            try:
                with psycopg.connect() as conn:
                    conn.execute("""UPDATE salvabolsa.operaciones_pasarela SET proximo_intento_at=%s
                        WHERE pago_id=%s AND tipo='PAGO'""", (espera(pago, instante), pago['id']))
            except Exception:
                logger.error('Webpay: no se pudo reprogramar el pago %s.', pago['id'])
        if time.monotonic() - inicio >= PRESUPUESTO:
            break
    return cambiados
