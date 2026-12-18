import re
from uuid import UUID, uuid4

import pytest
import requests
from transbank.common.integration_type import IntegrationType
from transbank.error.transaction_create_error import TransactionCreateError

from app.integraciones import webpay

CODIGO_PRUEBA = '597055555532'
CLAVE_PRUEBA = '579B532A7440BB0C9079DED94D31EA1615BACEB56610332264630D42D0A36B1C'
TOKEN = '0a' * 32
PAGO = UUID('ab12cd34' + '0' * 24)


class Doble:
    """Transaction del SDK sin red: cada método responde o lanza lo configurado."""

    def __init__(self, respuestas):
        self.respuestas = respuestas
        self.llamadas = []

    def _responder(self, metodo, *args):
        self.llamadas.append((metodo, *args))
        respuesta = self.respuestas[metodo]
        if isinstance(respuesta, list):
            respuesta = respuesta.pop(0)
        if isinstance(respuesta, BaseException):
            raise respuesta
        return respuesta

    def create(self, *args):
        return self._responder('create', *args)

    def commit(self, *args):
        return self._responder('commit', *args)

    def status(self, *args):
        return self._responder('status', *args)

    def refund(self, *args):
        return self._responder('refund', *args)


@pytest.fixture(autouse=True)
def entorno(monkeypatch):
    for nombre in ('SALVABOLSA_TRANSBANK_AMBIENTE', 'SALVABOLSA_TRANSBANK_CODIGO',
                   'SALVABOLSA_TRANSBANK_API_KEY'):
        monkeypatch.delenv(nombre, raising=False)
    monkeypatch.setenv('SALVABOLSA_API_URL', 'http://api.test/')


@pytest.fixture
def doble(monkeypatch):
    def crear(**respuestas):
        transaccion = Doble(respuestas)
        monkeypatch.setattr(webpay, 'transaccion', lambda: transaccion)
        return transaccion
    return crear


def test_credenciales_integracion_por_defecto():
    opciones = webpay.transaccion().options
    assert (opciones.commerce_code, opciones.api_key) == (CODIGO_PRUEBA, CLAVE_PRUEBA)
    assert opciones.integration_type == IntegrationType.TEST
    assert opciones.timeout == 10


def test_credenciales_configuradas(monkeypatch):
    monkeypatch.setenv('SALVABOLSA_TRANSBANK_CODIGO', '597000000001')
    monkeypatch.setenv('SALVABOLSA_TRANSBANK_API_KEY', 'clave-propia')
    opciones = webpay.transaccion().options
    assert (opciones.commerce_code, opciones.api_key) == ('597000000001', 'clave-propia')


def test_produccion_exige_credenciales(monkeypatch):
    monkeypatch.setenv('SALVABOLSA_TRANSBANK_AMBIENTE', 'produccion')
    with pytest.raises(webpay.ErrorWebpay):
        webpay.transaccion()
    monkeypatch.setenv('SALVABOLSA_TRANSBANK_CODIGO', '597000000001')
    monkeypatch.setenv('SALVABOLSA_TRANSBANK_API_KEY', 'clave-propia')
    assert webpay.transaccion().options.integration_type == IntegrationType.LIVE


@pytest.mark.parametrize('variable', ['SALVABOLSA_TRANSBANK_CODIGO', 'SALVABOLSA_TRANSBANK_API_KEY'])
def test_credencial_incompleta_falla(monkeypatch, variable):
    monkeypatch.setenv(variable, 'solo-una')
    with pytest.raises(webpay.ErrorWebpay) as exc:
        webpay.transaccion()
    assert 'solo-una' not in str(exc.value)


@pytest.mark.parametrize('valor', ['', 'prod', 'INTEGRACION'])
def test_ambiente_invalido(monkeypatch, valor):
    monkeypatch.setenv('SALVABOLSA_TRANSBANK_AMBIENTE', valor)
    with pytest.raises(webpay.ErrorWebpay):
        webpay.transaccion()
    with pytest.raises(webpay.ErrorWebpay):
        webpay.url_formulario()


@pytest.mark.parametrize('valor', [None, '', 'ftp://api.test', 'localhost:8000', 'http://', '/api'])
def test_url_api_invalida(monkeypatch, valor):
    if valor is None:
        monkeypatch.delenv('SALVABOLSA_API_URL')
    else:
        monkeypatch.setenv('SALVABOLSA_API_URL', valor)
    with pytest.raises(webpay.ErrorWebpay):
        webpay.url_retorno()


def test_urls_de_retorno_y_formulario(monkeypatch):
    assert webpay.url_api() == 'http://api.test'
    assert webpay.url_retorno() == 'http://api.test/api/v1/pagos/webpay/retorno'
    assert webpay.url_formulario() == 'https://webpay3gint.transbank.cl/webpayserver/initTransaction'
    monkeypatch.setenv('SALVABOLSA_TRANSBANK_AMBIENTE', 'produccion')
    assert webpay.url_formulario() == 'https://webpay3g.transbank.cl/webpayserver/initTransaction'


def test_orden_compra_corta_y_larga():
    pago = UUID('ab12cd34' + '0' * 24)
    assert webpay.orden_compra('P-20261217-0001', pago) == 'P-20261217-0001-ab12cd34'
    largo = webpay.orden_compra('P-20261217-' + '9' * 19, pago)
    assert largo == pago.hex[:26] and len(largo) == 26


def test_orden_compra_solo_caracteres_permitidos():
    orden = webpay.orden_compra('P-20261217-0001', uuid4())
    assert len(orden) <= 26 and re.fullmatch(r'[A-Za-z0-9-]+', orden)
    pago = uuid4()
    assert webpay.orden_compra('Pedido ñ', pago) == pago.hex[:26]


def test_crear_envia_orden_sesion_monto_y_retorno(doble):
    transaccion = doble(create={'token': TOKEN, 'url': webpay.url_formulario()})
    assert webpay.crear(pago_id=PAGO, numero_pedido='P-20261217-0001', monto=2990) == TOKEN
    assert transaccion.llamadas == [('create', 'P-20261217-0001-ab12cd34', str(PAGO), 2990,
                                     'http://api.test/api/v1/pagos/webpay/retorno')]


@pytest.mark.parametrize('respuesta', [TransactionCreateError('detalle privado', 422),
    requests.ConnectionError('detalle privado'), requests.Timeout(), {}, {'token': 'corto'}, None])
def test_crear_error_y_red_son_error_webpay(doble, respuesta):
    doble(create=respuesta)
    with pytest.raises(webpay.ErrorWebpay) as exc:
        webpay.crear(pago_id=PAGO, numero_pedido='P-20261217-0001', monto=2990)
    assert 'detalle privado' not in str(exc.value)
