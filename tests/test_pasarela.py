from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone
from uuid import uuid4

import pytest

from app.integraciones import pasarela, webpay


def argumentos():
    return dict(pago_id=uuid4(), idempotencia=uuid4(), numero_pedido='P-20261203-0001',
                monto=2990, vence_at=datetime.now(timezone.utc), url_retorno='salvabolsa://pedidos')


@pytest.mark.parametrize('configuracion', [None, '', 'real', 'SIMULADOR'])
def test_no_configurada(monkeypatch, configuracion):
    if configuracion is None:
        monkeypatch.delenv('SALVABOLSA_PASARELA', raising=False)
    else:
        monkeypatch.setenv('SALVABOLSA_PASARELA', configuracion)
    with pytest.raises(pasarela.ErrorPasarela):
        pasarela.crear_sesion(**argumentos())


def test_determinismo_concurrente_y_url_recuperable(monkeypatch):
    monkeypatch.setenv('SALVABOLSA_PASARELA', 'simulador')
    monkeypatch.delenv('SALVABOLSA_PASARELA_URL', raising=False)
    args = argumentos()
    with ThreadPoolExecutor(max_workers=2) as pool:
        resultados = list(pool.map(lambda _: pasarela.crear_sesion(**args), range(2)))
    a, b = resultados
    assert a == b and a.sesion_id.startswith('ps_')
    assert a.url == 'https://certificacion.pasarela.example/checkout/' + a.sesion_id
    assert pasarela.url_sesion(a.sesion_id) == a.url
    assert pasarela.crear_sesion(**(args | {'idempotencia': uuid4()})).sesion_id != a.sesion_id
    assert pasarela.PROVEEDOR == 'SIMULADOR'
    monkeypatch.setenv('SALVABOLSA_PASARELA_URL', 'https://prueba.example/pagar/')
    assert pasarela.url_sesion(a.sesion_id) == 'https://prueba.example/pagar/' + a.sesion_id


def test_respuesta_perdida_no_cambia_sesion(monkeypatch):
    monkeypatch.setenv('SALVABOLSA_PASARELA', 'simulador')
    args = argumentos()
    perdida = pasarela.crear_sesion(**args)
    assert pasarela.crear_sesion(**args) == perdida


TOKEN = 'ab' * 32


@pytest.mark.parametrize('configuracion,proveedor', [(None, 'SIMULADOR'), ('simulador', 'SIMULADOR'),
                                                     ('transbank', 'TRANSBANK')])
def test_proveedor_pagos(monkeypatch, configuracion, proveedor):
    if configuracion is None:
        monkeypatch.delenv('SALVABOLSA_PASARELA', raising=False)
    else:
        monkeypatch.setenv('SALVABOLSA_PASARELA', configuracion)
    assert pasarela.proveedor_pagos() == proveedor


def test_transbank_crea_sesion_con_url_ir(monkeypatch):
    monkeypatch.setenv('SALVABOLSA_PASARELA', 'transbank')
    monkeypatch.setenv('SALVABOLSA_API_URL', 'http://api.test/')
    llamadas = []
    monkeypatch.setattr(webpay, 'crear', lambda **kw: llamadas.append(kw) or TOKEN)
    args = argumentos()
    sesion = pasarela.crear_sesion(**args)
    assert sesion == pasarela.SesionExterna(TOKEN, f'http://api.test/api/v1/pagos/webpay/{TOKEN}/ir')
    assert llamadas == [dict(pago_id=args['pago_id'], numero_pedido=args['numero_pedido'], monto=args['monto'])]
    assert pasarela.url_sesion(TOKEN, 'TRANSBANK') == sesion.url


@pytest.mark.parametrize('falla', ['crear', 'url_api'])
def test_transbank_error_es_error_pasarela(monkeypatch, falla):
    monkeypatch.setenv('SALVABOLSA_PASARELA', 'transbank')
    if falla == 'crear':
        monkeypatch.setenv('SALVABOLSA_API_URL', 'http://api.test')
        def crear(**kw):
            raise webpay.ErrorWebpay('detalle')
        monkeypatch.setattr(webpay, 'crear', crear)
    else:
        monkeypatch.delenv('SALVABOLSA_API_URL', raising=False)
        monkeypatch.setattr(webpay, 'crear', lambda **kw: TOKEN)
    with pytest.raises(pasarela.ErrorPasarela):
        pasarela.crear_sesion(**argumentos())


def test_transferir_simulado_con_transbank(monkeypatch):
    # Webpay Plus no transfiere a cuentas de terceros: los retiros siguen en el simulador.
    monkeypatch.setenv('SALVABOLSA_PASARELA', 'transbank')
    args = dict(transferencia_id=uuid4(), idempotencia=uuid4(), monto=17000, cuenta={})
    referencia = pasarela.transferir(**args)
    assert referencia.startswith('tr_') and referencia == pasarela.transferir(**args)


def test_transbank_reembolsar_usa_token_del_pago(monkeypatch):
    # El proveedor del pago manda, aunque la configuración haya cambiado después.
    monkeypatch.setenv('SALVABOLSA_PASARELA', 'simulador')
    llamadas = []
    monkeypatch.setattr(webpay, 'reembolsar', lambda token, monto: llamadas.append((token, monto)))
    pago = uuid4()
    referencia = pasarela.reembolsar(pago_id=pago, idempotencia=uuid4(), monto=2990,
                                     proveedor='TRANSBANK', sesion_externa_id=TOKEN)
    assert referencia == f'tbk-reembolso:{pago}' and llamadas == [(TOKEN, 2990)]


def test_transbank_reembolsar_error_es_error_pasarela(monkeypatch):
    def fallar(token, monto):
        raise webpay.ErrorWebpay('detalle')
    monkeypatch.setattr(webpay, 'reembolsar', fallar)
    with pytest.raises(pasarela.ErrorPasarela):
        pasarela.reembolsar(pago_id=uuid4(), idempotencia=uuid4(), monto=2990,
                            proveedor='TRANSBANK', sesion_externa_id=TOKEN)
