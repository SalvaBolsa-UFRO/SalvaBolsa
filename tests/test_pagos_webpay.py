import re
from datetime import datetime
from unittest.mock import MagicMock

import psycopg
import pytest
from fastapi.testclient import TestClient

from app.main import app
from app.servicios import eventos_pago, reloj
from test_carrito import filas, pg  # noqa: F401
from test_credenciales import claves  # noqa: F401
from test_eventos_pago import SECRETO, enviar
from test_pagos import pagar, pedido, transbank  # noqa: F401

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
