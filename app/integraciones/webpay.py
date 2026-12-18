"""Webpay Plus de Transbank: el único módulo que usa el SDK oficial."""
import re
from os import getenv
from urllib.parse import urlsplit

from requests import RequestException
from transbank.common.integration_api_keys import IntegrationApiKeys
from transbank.common.integration_commerce_codes import IntegrationCommerceCodes
from transbank.common.integration_type import IntegrationType
from transbank.common.options import WebpayOptions
from transbank.error.transbank_error import TransbankError
from transbank.webpay.webpay_plus.transaction import Transaction

TRANSBANK = 'TRANSBANK'
# El SDK espera 600 s por defecto; una respuesta lenta no debe retener al vecino.
TIMEOUT = 10
AMBIENTES = {'integracion': IntegrationType.TEST, 'produccion': IntegrationType.LIVE}
TOKEN = re.compile(r'[0-9a-fA-F]{64}')
URL_FORMULARIO = {'integracion': 'https://webpay3gint.transbank.cl/webpayserver/initTransaction',
                  'produccion': 'https://webpay3g.transbank.cl/webpayserver/initTransaction'}


class ErrorWebpay(Exception):
    pass


def ambiente():
    valor = getenv('SALVABOLSA_TRANSBANK_AMBIENTE', 'integracion')
    if valor not in AMBIENTES:
        raise ErrorWebpay('Ambiente de Transbank no válido.')
    return valor


def transaccion():
    actual = ambiente()
    codigo = getenv('SALVABOLSA_TRANSBANK_CODIGO')
    clave = getenv('SALVABOLSA_TRANSBANK_API_KEY')
    if not codigo and not clave and actual == 'integracion':
        # Credenciales públicas de prueba que Transbank publica para integración.
        codigo, clave = IntegrationCommerceCodes.WEBPAY_PLUS, IntegrationApiKeys.WEBPAY
    if not codigo or not clave:
        raise ErrorWebpay('Faltan las credenciales de Transbank.')
    return Transaction(WebpayOptions(codigo, clave, AMBIENTES[actual], timeout=TIMEOUT))


def url_api():
    valor = (getenv('SALVABOLSA_API_URL') or '').rstrip('/')
    uri = urlsplit(valor)
    if uri.scheme not in ('http', 'https') or not uri.hostname:
        raise ErrorWebpay('SALVABOLSA_API_URL debe ser una URL http o https.')
    return valor


def url_retorno():
    return url_api() + '/api/v1/pagos/webpay/retorno'


def url_formulario():
    return URL_FORMULARIO[ambiente()]


def orden_compra(numero_pedido, pago_id):
    """buy_order de Transbank: máximo 26 caracteres y único por transacción."""
    orden = f'{numero_pedido}-{pago_id.hex[:8]}'
    if len(orden) <= 26 and re.fullmatch(r'[A-Za-z0-9-]+', orden):
        return orden
    return pago_id.hex[:26]


def crear(*, pago_id, numero_pedido, monto):
    """Crea la transacción y devuelve su token (64 caracteres hexadecimales)."""
    try:
        respuesta = transaccion().create(orden_compra(numero_pedido, pago_id), str(pago_id),
                                         monto, url_retorno())
        token = respuesta['token']
    except (TransbankError, RequestException, KeyError, TypeError):
        raise ErrorWebpay('No se pudo crear la transacción en Webpay.') from None
    if not isinstance(token, str) or not TOKEN.fullmatch(token):
        raise ErrorWebpay('Webpay respondió un token inválido.')
    return token
