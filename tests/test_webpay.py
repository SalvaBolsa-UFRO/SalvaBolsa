import pytest
from transbank.common.integration_type import IntegrationType

from app.integraciones import webpay

CODIGO_PRUEBA = '597055555532'
CLAVE_PRUEBA = '579B532A7440BB0C9079DED94D31EA1615BACEB56610332264630D42D0A36B1C'


@pytest.fixture(autouse=True)
def entorno(monkeypatch):
    for nombre in ('SALVABOLSA_TRANSBANK_AMBIENTE', 'SALVABOLSA_TRANSBANK_CODIGO',
                   'SALVABOLSA_TRANSBANK_API_KEY'):
        monkeypatch.delenv(nombre, raising=False)
    monkeypatch.setenv('SALVABOLSA_API_URL', 'http://api.test/')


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
