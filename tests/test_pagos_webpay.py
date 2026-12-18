import re
from datetime import datetime, timedelta
from unittest.mock import MagicMock
from uuid import uuid4

import psycopg
import pytest
from fastapi.testclient import TestClient

from app.integraciones import webpay
from app.main import app
from app.servicios import eventos_pago, pagos_webpay, reloj
from test_carrito import AHORA, agregar, filas, pg  # noqa: F401
from test_credenciales import claves  # noqa: F401
from test_eventos_pago import SECRETO, enviar
from test_pagos import pagar, pedido, transbank  # noqa: F401
from test_webpay import Doble, respuesta

FORMULARIO = 'https://webpay3gint.transbank.cl/webpayserver/initTransaction'


def ir(cliente, token, **kw):
    return cliente.get(f'/api/v1/pagos/webpay/{token}/ir', **kw)


@pytest.fixture
def cliente(monkeypatch):
    monkeypatch.setattr(psycopg, 'connect', MagicMock(side_effect=AssertionError('No debe conectar')))
    return TestClient(app)


@pytest.fixture
def pagado(pg, pedido, transbank):  # noqa: F811
    res = pagar(pg, pedido['pedidoId'])
    assert res.status_code == 201, res.text
    return res.json()


@pytest.mark.parametrize('token', ['x' * 64, 'ab' * 31, 'ab' * 33, 'ab' * 31 + 'g1'])
def test_ir_token_invalido_404(cliente, token):
    res = ir(cliente, token)
    assert res.status_code == 404 and res.headers['content-type'].startswith('text/html')
    psycopg.connect.assert_not_called()


def test_pg_ir_formulario(pg, pagado):
    token = pagado['sesionPagoId']
    res = ir(pg['cliente'], token)
    assert res.status_code == 200 and res.headers['content-type'].startswith('text/html')
    assert f'<form method="post" action="{FORMULARIO}">' in res.text
    assert f'<input type="hidden" name="token_ws" value="{token}">' in res.text
    nonce = re.search(r'<script nonce="([^"]+)">document\.forms\[0\]\.submit\(\)</script>', res.text).group(1)
    politica = res.headers['content-security-policy']
    assert f"script-src 'nonce-{nonce}'" in politica and "default-src 'none'" in politica
    assert 'form-action https://webpay3gint.transbank.cl' in politica
    assert res.headers['cache-control'] == 'no-store' and res.headers['referrer-policy'] == 'no-referrer'


def test_pg_ir_token_desconocido_404(pg, pagado):
    res = ir(pg['cliente'], 'ef' * 32)
    assert res.status_code == 404 and res.headers['content-type'].startswith('text/html')


@pytest.mark.parametrize('estado', ['RECHAZADO', 'VENCIDO', 'APROBADO'])
def test_pg_ir_pago_terminado_redirige(pg, pagado, estado):
    filas(pg, """UPDATE salvabolsa.pagos SET estado=%s,url_retorno='https://web.test/resultado',
        aprobado_at=CASE WHEN %s='APROBADO' THEN now() END RETURNING id""", (estado, estado))
    res = ir(pg['cliente'], pagado['sesionPagoId'], follow_redirects=False)
    assert res.status_code == 303 and res.headers['location'] == 'https://web.test/resultado'


def test_pg_ir_pago_terminado_sin_url_retorno(pg, pagado):
    filas(pg, "UPDATE salvabolsa.pagos SET estado='RECHAZADO',url_retorno=NULL RETURNING id")
    res = ir(pg['cliente'], pagado['sesionPagoId'], follow_redirects=False)
    assert res.status_code == 200 and 'Mis rescates' in res.text and 'token_ws' not in res.text


def evento_aprobado(pagado, **cambios):
    return eventos_pago.WebhookEventoPago(**(dict(
        eventId='tbk:' + pagado['sesionPagoId'], tipo='PAGO_APROBADO',
        ocurridoEn=datetime.now(reloj.SANTIAGO), sesionPagoId=pagado['sesionPagoId'],
        numeroPedido=pagado['numeroPedido'], monto=pagado['monto'], moneda='CLP') | cambios))


def test_pg_procesa_evento_de_transbank(pg, pagado, claves):  # noqa: F811
    respuesta = eventos_pago.procesar(evento_aprobado(pagado), proveedor='TRANSBANK')
    assert (respuesta['resultado'], respuesta['efecto']) == ('PROCESADO', 'PEDIDO_CONFIRMADO')
    assert filas(pg, 'SELECT estado FROM salvabolsa.pagos') == [{'estado': 'APROBADO'}]


def test_pg_webhook_simulador_no_toca_pago_transbank(pg, pagado, monkeypatch):
    # El webhook firmado es del simulador: no puede aprobar un pago de Transbank.
    monkeypatch.setenv('SALVABOLSA_PASARELA_SECRETO', SECRETO)
    res = enviar(pg['cliente'], evento_aprobado(pagado).model_dump(mode='json'))
    assert res.status_code == 404
    assert filas(pg, 'SELECT estado FROM salvabolsa.pagos') == [{'estado': 'PENDIENTE'}]


RESULTADO = 'https://web.test/vecino/carrito/resultado'


@pytest.fixture(autouse=True)
def origen_web(monkeypatch):
    # La vuelta solo redirige a la web configurada (los mismos orígenes de CORS) o a la app.
    monkeypatch.setenv('SALVABOLSA_WEB_ORIGINS', 'https://web.test')


def volver(cliente, **parametros):
    return cliente.get('/api/v1/pagos/webpay/retorno', params=parametros, follow_redirects=False)


@pytest.fixture
def webpay_responde(pg, pagado, monkeypatch):
    """Fija la url de retorno y lo que responde Transbank al confirmar."""
    filas(pg, 'UPDATE salvabolsa.pagos SET url_retorno=%s RETURNING id', (RESULTADO,))
    llamadas = []
    def responder(resultado):
        def confirmar(token):
            llamadas.append(token)
            return resultado
        monkeypatch.setattr(webpay, 'confirmar', confirmar)
        return llamadas
    return responder


def test_pg_retorno_aprobado_confirma_pedido(pg, pagado, claves, webpay_responde):  # noqa: F811
    token = pagado['sesionPagoId']
    llamadas = webpay_responde(webpay.Resultado('APROBADO', pagado['monto'], 'P-orden-1', 'status=AUTHORIZED'))
    res = volver(pg['cliente'], token_ws=token)
    assert res.status_code == 303 and res.headers['location'] == RESULTADO and llamadas == [token]
    pago, = filas(pg, 'SELECT estado,transaccion_externa_id FROM salvabolsa.pagos')
    assert pago == {'estado': 'APROBADO', 'transaccion_externa_id': 'P-orden-1'}
    assert filas(pg, 'SELECT estado FROM salvabolsa.pedidos') == [{'estado': 'CONFIRMADO'}]
    assert len(filas(pg, 'SELECT id FROM salvabolsa.credenciales_retiro')) == 1
    assert filas(pg, 'SELECT proveedor,evento_externo_id FROM salvabolsa.eventos_pasarela') == [
        {'proveedor': 'TRANSBANK', 'evento_externo_id': 'tbk:' + token}]


def test_pg_retorno_rechazado_permite_reintentar(pg, pagado, pedido, webpay_responde):  # noqa: F811
    webpay_responde(webpay.Resultado('RECHAZADO', pagado['monto'], 'P-orden-1', 'status=FAILED response_code=-1'))
    assert volver(pg['cliente'], token_ws=pagado['sesionPagoId']).status_code == 303
    assert filas(pg, 'SELECT estado FROM salvabolsa.pagos') == [{'estado': 'RECHAZADO'}]
    assert filas(pg, 'SELECT estado FROM salvabolsa.pedidos') == [{'estado': 'EN_CARRITO'}]
    otro = pagar(pg, pedido['pedidoId'])
    assert otro.status_code == 201 and otro.json()['sesionPagoId'] != pagado['sesionPagoId']


@pytest.mark.parametrize('estado', ['SIN_RESPUESTA', 'INICIADO'])
def test_pg_retorno_sin_respuesta_deja_pendiente(pg, pagado, webpay_responde, estado):
    webpay_responde(webpay.Resultado(estado))
    res = volver(pg['cliente'], token_ws=pagado['sesionPagoId'])
    assert res.status_code == 303 and res.headers['location'] == RESULTADO
    assert filas(pg, 'SELECT estado FROM salvabolsa.pagos') == [{'estado': 'PENDIENTE'}]
    assert filas(pg, 'SELECT id FROM salvabolsa.eventos_pasarela') == []


def test_pg_retorno_error_al_aplicar_igual_vuelve(pg, pagado, webpay_responde, monkeypatch):
    webpay_responde(webpay.Resultado('APROBADO', pagado['monto'], 'P-orden-1', 'status=AUTHORIZED'))
    monkeypatch.setattr(eventos_pago, 'procesar', MagicMock(side_effect=RuntimeError('privado')))
    res = volver(pg['cliente'], token_ws=pagado['sesionPagoId'])
    assert res.status_code == 303 and res.headers['location'] == RESULTADO
    assert filas(pg, 'SELECT estado FROM salvabolsa.pagos') == [{'estado': 'PENDIENTE'}]


def test_pg_retorno_token_desconocido_404(pg, pagado):
    res = volver(pg['cliente'], token_ws='ef' * 32)
    assert res.status_code == 404 and res.headers['content-type'].startswith('text/html')


@pytest.mark.parametrize('parametros', [{}, {'token_ws': 'corto'}, {'token_ws': 'x' * 64}, {'otro': '1'}])
def test_retorno_parametros_invalidos_400(cliente, parametros):
    res = volver(cliente, **parametros)
    assert res.status_code == 400 and res.headers['content-type'].startswith('text/html')
    psycopg.connect.assert_not_called()


def volver_post(cliente, cuerpo, tipo='application/x-www-form-urlencoded'):
    return cliente.post('/api/v1/pagos/webpay/retorno', content=cuerpo,
                        headers={'Content-Type': tipo}, follow_redirects=False)


def test_pg_retorno_post_formulario(pg, pagado, claves, webpay_responde):  # noqa: F811
    # En integración, Webpay vuelve por POST cuando el vecino anula; se acepta igual que el GET.
    webpay_responde(webpay.Resultado('APROBADO', pagado['monto'], 'P-orden-1', 'status=AUTHORIZED'))
    res = volver_post(pg['cliente'], f"token_ws={pagado['sesionPagoId']}")
    assert res.status_code == 303 and res.headers['location'] == RESULTADO
    assert filas(pg, 'SELECT estado FROM salvabolsa.pagos') == [{'estado': 'APROBADO'}]


@pytest.mark.parametrize('cuerpo,tipo', [(b'token_ws=\xff', 'application/x-www-form-urlencoded'),
    ('&'.join(f'c{i}=1' for i in range(20)), 'application/x-www-form-urlencoded'),
    ('token_ws=' + 'a' * 5000, 'application/x-www-form-urlencoded'),
    ('{"token_ws": "x"}', 'application/json')])
def test_retorno_post_invalido_400(cliente, cuerpo, tipo):
    res = volver_post(cliente, cuerpo, tipo)
    assert res.status_code == 400 and res.headers['content-type'].startswith('text/html')
    psycopg.connect.assert_not_called()


APP = 'salvabolsa://app/vecino/carrito/p1/resultado'


def test_pg_retorno_salvabolsa_html(pg, pagado, webpay_responde):
    # Chrome puede bloquear un 303 a un esquema propio: se muestra un enlace que abre la app.
    webpay_responde(webpay.Resultado('INICIADO'))
    filas(pg, 'UPDATE salvabolsa.pagos SET url_retorno=%s RETURNING id', (APP,))
    res = volver(pg['cliente'], token_ws=pagado['sesionPagoId'])
    assert res.status_code == 200 and res.headers['content-type'].startswith('text/html')
    assert f'<a href="{APP}">Volver a SalvaBolsa</a>' in res.text
    assert f'<meta http-equiv="refresh" content="0;url={APP}">' in res.text


def test_pg_ir_terminado_salvabolsa_html(pg, pagado):
    filas(pg, "UPDATE salvabolsa.pagos SET estado='RECHAZADO',url_retorno=%s RETURNING id", (APP,))
    res = ir(pg['cliente'], pagado['sesionPagoId'], follow_redirects=False)
    assert res.status_code == 200 and f'<a href="{APP}">Volver a SalvaBolsa</a>' in res.text


def movimientos(pg):
    return filas(pg, 'SELECT origen,destino,monto_clp FROM salvabolsa.movimientos_financieros')


def test_pg_retorno_dos_veces_un_solo_efecto(pg, pagado, claves, monkeypatch):  # noqa: F811
    # Recargar la página de vuelta no confirma dos veces: el segundo commit ni siquiera se intenta.
    filas(pg, 'UPDATE salvabolsa.pagos SET url_retorno=%s RETURNING id', (RESULTADO,))
    transaccion = Doble(dict(commit=[respuesta(amount=pagado['monto'])]))
    monkeypatch.setattr(webpay, 'transaccion', lambda: transaccion)
    for _ in range(2):
        assert volver(pg['cliente'], token_ws=pagado['sesionPagoId']).status_code == 303
    assert transaccion.llamadas == [('commit', pagado['sesionPagoId'])]
    assert movimientos(pg) == [{'origen': 'EXTERNO', 'destino': 'EN_CUSTODIA', 'monto_clp': pagado['monto']}]
    assert len(filas(pg, 'SELECT id FROM salvabolsa.credenciales_retiro')) == 1


def test_pg_dos_vueltas_simultaneas_un_solo_efecto(pg, pagado, claves):  # noqa: F811
    # Dos vueltas que leyeron el pago pendiente: el mismo event_id hace que la segunda se ignore.
    pago = pagos_webpay.pago_por_token(pagado['sesionPagoId'])
    aprobado = webpay.Resultado('APROBADO', pagado['monto'], 'P-orden-1', 'status=AUTHORIZED')
    primera = pagos_webpay.aplicar(pago, aprobado, 'tbk:' + pagado['sesionPagoId'])
    segunda = pagos_webpay.aplicar(pago, aprobado, 'tbk:' + pagado['sesionPagoId'])
    assert (primera['resultado'], segunda['resultado']) == ('PROCESADO', 'DUPLICADO_IGNORADO')
    assert len(movimientos(pg)) == 1


def test_pg_retorno_monto_distinto_no_cambia_pago(pg, pagado, webpay_responde):
    webpay_responde(webpay.Resultado('APROBADO', pagado['monto'] + 1, 'P-orden-1', 'status=AUTHORIZED'))
    res = volver(pg['cliente'], token_ws=pagado['sesionPagoId'])
    assert res.status_code == 303 and res.headers['location'] == RESULTADO
    assert filas(pg, 'SELECT estado FROM salvabolsa.pagos') == [{'estado': 'PENDIENTE'}]
    assert movimientos(pg) == [] and filas(pg, 'SELECT id FROM salvabolsa.eventos_pasarela') == []


def ids_pago(pg):
    pago, = filas(pg, 'SELECT p.id,pe.numero FROM salvabolsa.pagos p JOIN salvabolsa.pedidos pe ON pe.id=p.pedido_id')
    return str(pago['id']), webpay.orden_compra(pago['numero'], pago['id'])


@pytest.mark.parametrize('metodo', ['get', 'post'])
def test_pg_anulado_rechaza_y_permite_reintentar(pg, pagado, pedido, webpay_responde, metodo):  # noqa: F811
    llamadas = webpay_responde(webpay.Resultado('APROBADO', pagado['monto'], 'x', 'no debe usarse'))
    pago_id, orden = ids_pago(pg)
    datos = dict(TBK_TOKEN=pagado['sesionPagoId'], TBK_ORDEN_COMPRA=orden, TBK_ID_SESION=pago_id)
    if metodo == 'get':
        res = volver(pg['cliente'], **datos)
    else:
        res = volver_post(pg['cliente'], '&'.join(f'{k}={v}' for k, v in datos.items()))
    assert res.status_code == 303 and res.headers['location'] == RESULTADO
    assert llamadas == []  # Anular no requiere commit.
    assert filas(pg, 'SELECT estado FROM salvabolsa.pagos') == [{'estado': 'RECHAZADO'}]
    assert filas(pg, 'SELECT evento_externo_id FROM salvabolsa.eventos_pasarela') == [
        {'evento_externo_id': 'tbk:' + pagado['sesionPagoId']}]
    assert pagar(pg, pedido['pedidoId']).status_code == 201


def test_pg_error_con_token_ws_y_tbk_token_es_anulado(pg, pagado, webpay_responde):
    llamadas = webpay_responde(webpay.Resultado('APROBADO', pagado['monto'], 'x', 'no debe usarse'))
    pago_id, orden = ids_pago(pg)
    token = pagado['sesionPagoId']
    res = volver(pg['cliente'], token_ws=token, TBK_TOKEN=token, TBK_ORDEN_COMPRA=orden, TBK_ID_SESION=pago_id)
    assert res.status_code == 303 and llamadas == []
    assert filas(pg, 'SELECT estado FROM salvabolsa.pagos') == [{'estado': 'RECHAZADO'}]


@pytest.mark.parametrize('parametros', [{'TBK_TOKEN': 'corto'}, {'TBK_TOKEN': 'ab' * 32, 'otro': '1'}])
def test_retorno_anulado_invalido_400(cliente, parametros):
    assert volver(cliente, **parametros).status_code == 400
    psycopg.connect.assert_not_called()


@pytest.mark.parametrize('clave_sesion', ['TBK_ID_SESION', 'TBK_ID_SESSION'])
def test_pg_tiempo_agotado_vence_pago(pg, pagado, webpay_responde, clave_sesion):
    # La documentación de Transbank escribe la sesión de las dos formas.
    llamadas = webpay_responde(webpay.Resultado('APROBADO', pagado['monto'], 'x', 'no debe usarse'))
    pago_id, orden = ids_pago(pg)
    res = volver(pg['cliente'], **{'TBK_ORDEN_COMPRA': orden, clave_sesion: pago_id})
    assert res.status_code == 303 and res.headers['location'] == RESULTADO and llamadas == []
    assert filas(pg, 'SELECT estado FROM salvabolsa.pagos') == [{'estado': 'VENCIDO'}]
    assert filas(pg, 'SELECT evento_externo_id FROM salvabolsa.eventos_pasarela') == [
        {'evento_externo_id': 'tbk-vencida:' + pago_id}]


@pytest.mark.parametrize('cambio', ['orden', 'sesion', 'uuid'])
def test_pg_tiempo_agotado_orden_ajena_400(pg, pagado, cambio):
    pago_id, orden = ids_pago(pg)
    datos = dict(TBK_ORDEN_COMPRA=orden, TBK_ID_SESION=pago_id)
    otra = orden[:-1] + ('1' if orden.endswith('0') else '0')  # Siempre distinta a la original.
    datos |= {'orden': {'TBK_ORDEN_COMPRA': otra}, 'sesion': {'TBK_ID_SESION': str(uuid4())},
              'uuid': {'TBK_ID_SESION': 'no-es-uuid'}}[cambio]
    assert volver(pg['cliente'], **datos).status_code == 400
    assert filas(pg, 'SELECT estado FROM salvabolsa.pagos') == [{'estado': 'PENDIENTE'}]


def test_pg_tiempo_agotado_y_luego_aprobado_igual_confirma(pg, pagado, claves, webpay_responde):  # noqa: F811
    # Si Transbank igual aprueba después, la lógica existente aplica el pago vencido.
    webpay_responde(webpay.Resultado('APROBADO', pagado['monto'], 'P-orden-1', 'status=AUTHORIZED'))
    pago_id, orden = ids_pago(pg)
    assert volver(pg['cliente'], TBK_ORDEN_COMPRA=orden, TBK_ID_SESION=pago_id).status_code == 303
    assert volver(pg['cliente'], token_ws=pagado['sesionPagoId']).status_code == 303
    assert filas(pg, 'SELECT estado FROM salvabolsa.pagos') == [{'estado': 'APROBADO'}]
    assert filas(pg, 'SELECT estado FROM salvabolsa.pedidos') == [{'estado': 'CONFIRMADO'}]


@pytest.fixture
def conciliacion(pg, monkeypatch):
    """Adelanta el reloj y fija lo que responde Transbank al confirmar en la conciliación."""
    llamadas = []
    def preparar(resultado, minutos=11):
        monkeypatch.setattr(reloj, 'ahora', lambda c: AHORA + timedelta(minutes=minutos))
        def confirmar(token):
            llamadas.append(token)
            if isinstance(resultado, BaseException):
                raise resultado
            return resultado
        monkeypatch.setattr(webpay, 'confirmar', confirmar)
        return llamadas
    return preparar


def test_pg_conciliar_pagado_sin_volver_confirma(pg, pagado, claves, conciliacion):  # noqa: F811
    # Pagó y cerró el navegador antes de volver: el planificador confirma con Transbank.
    llamadas = conciliacion(webpay.Resultado('APROBADO', pagado['monto'], 'P-orden-1', 'status=AUTHORIZED'))
    assert pagos_webpay.conciliar() == 1 and llamadas == [pagado['sesionPagoId']]
    assert filas(pg, 'SELECT estado FROM salvabolsa.pagos') == [{'estado': 'APROBADO'}]
    assert filas(pg, 'SELECT estado FROM salvabolsa.pedidos') == [{'estado': 'CONFIRMADO'}]
    assert pagos_webpay.conciliar() == 0 and len(llamadas) == 1


def test_pg_conciliar_iniciado_vence(pg, pagado, conciliacion):
    conciliacion(webpay.Resultado('INICIADO'))
    assert pagos_webpay.conciliar() == 1
    assert filas(pg, 'SELECT estado FROM salvabolsa.pagos') == [{'estado': 'VENCIDO'}]


@pytest.mark.parametrize('minutos', [10, 7 * 24 * 60])
def test_pg_conciliar_ignora_recientes_y_antiguos(pg, pagado, conciliacion, minutos):
    llamadas = conciliacion(webpay.Resultado('INICIADO'), minutos)
    assert pagos_webpay.conciliar() == 0 and llamadas == []


def test_pg_conciliar_ignora_simulador(pg, pedido, conciliacion):  # noqa: F811
    assert pagar(pg, pedido['pedidoId']).status_code == 201
    llamadas = conciliacion(webpay.Resultado('INICIADO'))
    assert pagos_webpay.conciliar() == 0 and llamadas == []


@pytest.mark.parametrize('resultado', [webpay.Resultado('SIN_RESPUESTA'), RuntimeError('privado')])
def test_pg_conciliar_sin_respuesta_no_cambia(pg, pagado, conciliacion, resultado):
    conciliacion(resultado)
    assert pagos_webpay.conciliar() == 0
    assert filas(pg, 'SELECT estado FROM salvabolsa.pagos') == [{'estado': 'PENDIENTE'}]


@pytest.mark.parametrize('limite', [0, -1, 1.5, '1'])
def test_conciliar_limite_invalido(limite):
    with pytest.raises(ValueError):
        pagos_webpay.conciliar(limite)


def test_pg_anulado_y_luego_token_ws_no_confirma(pg, pagado, webpay_responde):
    # TBK_TOKEN no está autenticado: tras registrar la anulación no se captura el pago con commit,
    # porque esa aprobación se descartaría como evento duplicado de 'tbk:{token}'.
    llamadas = webpay_responde(webpay.Resultado('APROBADO', pagado['monto'], 'P-orden-1', 'status=AUTHORIZED'))
    pago_id, orden = ids_pago(pg)
    token = pagado['sesionPagoId']
    assert volver(pg['cliente'], TBK_TOKEN=token, TBK_ORDEN_COMPRA=orden, TBK_ID_SESION=pago_id).status_code == 303
    assert volver(pg['cliente'], token_ws=token).status_code == 303
    assert llamadas == []
    assert filas(pg, 'SELECT estado FROM salvabolsa.pagos') == [{'estado': 'RECHAZADO'}]



@pytest.mark.parametrize('destino', ['https://evil.example/vecino', 'https://web.test@evil.example/x',
                                     'http://web.test/vecino', '//evil.example/x'])
def test_pg_retorno_no_redirige_fuera_de_la_web(pg, pagado, webpay_responde, destino):
    webpay_responde(webpay.Resultado('INICIADO'))
    filas(pg, 'UPDATE salvabolsa.pagos SET url_retorno=%s RETURNING id', (destino,))
    res = volver(pg['cliente'], token_ws=pagado['sesionPagoId'])
    assert res.status_code == 200 and 'location' not in res.headers
    assert 'Este pago ya terminó' in res.text and 'evil' not in res.text


@pytest.fixture
def otro_pagado(pg, firmar, transbank):  # noqa: F811
    """Un segundo pago de Transbank, de otro vecino, creado después del primero."""
    headers = firmar(pg['nuevo_vecino'](), rol='VECINO')
    res = agregar(pg, pg['publicar'](), headers=headers)
    assert res.status_code == 201, res.text
    res = pagar(pg, res.json()['pedidos'][0]['pedidoId'], headers=headers)
    assert res.status_code == 201, res.text
    return res.json()


def test_pg_conciliar_espera_antes_de_reintentar(pg, pagado, conciliacion):
    # Sin respuesta de Transbank no se reintenta en cada ciclo de 10 s: se espera ~1/4 de la edad del pago.
    llamadas = conciliacion(webpay.Resultado('SIN_RESPUESTA'), minutos=20)
    assert pagos_webpay.conciliar() == 0 and pagos_webpay.conciliar() == 0
    assert llamadas == [pagado['sesionPagoId']]
    # A los 20 min se reprograma para los 25 (20 + 20/4): a los 24 aún no se consulta.
    # (La lista de llamadas del fixture es una sola y acumula.)
    conciliacion(webpay.Resultado('SIN_RESPUESTA'), minutos=24)
    assert pagos_webpay.conciliar() == 0 and len(llamadas) == 1
    conciliacion(webpay.Resultado('INICIADO'), minutos=26)
    assert pagos_webpay.conciliar() == 1 and llamadas == [pagado['sesionPagoId']] * 2


def test_pg_conciliar_atascado_no_bloquea_nuevos(pg, pagado, otro_pagado, conciliacion):
    # Un pago que no se resuelve (monto distinto) no ocupa el lugar de los más nuevos en cada ciclo.
    conciliacion(webpay.Resultado('APROBADO', pagado['monto'] + 1, 'x', 'status=AUTHORIZED'))
    assert pagos_webpay.conciliar(1) == 0
    llamadas = conciliacion(webpay.Resultado('INICIADO'))
    assert pagos_webpay.conciliar(1) == 1
    # Los dos se crearon en el mismo instante: el orden entre ellos no importa, sí que no se repita.
    assert sorted(llamadas) == sorted([pagado['sesionPagoId'], otro_pagado['sesionPagoId']])


def test_pg_conciliar_respeta_el_tope_por_ciclo(pg, pagado, otro_pagado, conciliacion, monkeypatch):
    # Con Transbank lento, un ciclo no retiene al planificador: el resto queda para el siguiente.
    monkeypatch.setattr(pagos_webpay, 'PRESUPUESTO', 0)
    llamadas = conciliacion(webpay.Resultado('INICIADO'))
    assert pagos_webpay.conciliar() == 1 and len(llamadas) == 1
    assert pagos_webpay.conciliar() == 1 and len(llamadas) == 2


ENLACE = '<a href="https://web.test/vecino/rescates">Ir a Mis rescates</a>'


def test_paginas_de_error_enlazan_a_mis_rescates(cliente, monkeypatch):
    # Sin un enlace, el vecino queda en una página de la API sin salida (en la web, sobre todo).
    monkeypatch.setenv('SALVABOLSA_WEB_URL', 'https://web.test/')
    assert ENLACE in ir(cliente, 'x' * 64).text  # 404
    assert ENLACE in volver(cliente, otro='1').text  # 400
    def fallar(parametros):
        raise RuntimeError('privado')
    monkeypatch.setattr(pagos_webpay, 'retorno', fallar)
    res = volver(cliente, token_ws='ab' * 32)
    assert res.status_code == 500 and ENLACE in res.text and 'privado' not in res.text


def test_pg_pago_terminado_enlaza_a_mis_rescates(pg, pagado, monkeypatch):
    monkeypatch.setenv('SALVABOLSA_WEB_URL', 'https://web.test')
    filas(pg, "UPDATE salvabolsa.pagos SET estado='RECHAZADO',url_retorno=NULL RETURNING id")
    res = ir(pg['cliente'], pagado['sesionPagoId'], follow_redirects=False)
    assert 'Este pago ya terminó' in res.text and ENLACE in res.text


def test_paginas_usan_los_colores_de_la_app(cliente):
    # Mismos colores que lib/app/tema.dart del front (crema, verde, texto): se ven en la web y en el teléfono.
    pagina = ir(cliente, 'x' * 64).text
    assert all(color in pagina for color in ('#fbf9f4', '#1b4332', '#1b1c19'))
