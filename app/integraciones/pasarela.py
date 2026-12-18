"""Pasarela de pagos: Webpay Plus con SALVABOLSA_PASARELA=transbank o el simulador local."""
from dataclasses import dataclass
from hashlib import sha256
from os import getenv
from urllib.parse import quote

from . import webpay

# Proveedor del simulador; también es el de las transferencias y del webhook firmado.
PROVEEDOR = 'SIMULADOR'


class ErrorPasarela(Exception):
    pass


@dataclass(frozen=True)
class SesionExterna:
    sesion_id: str
    url: str


def proveedor_pagos():
    return webpay.TRANSBANK if getenv('SALVABOLSA_PASARELA') == 'transbank' else PROVEEDOR


def url_sesion(sesion_id, proveedor=PROVEEDOR):
    if proveedor == webpay.TRANSBANK:
        # Webpay exige un POST con token_ws: la API sirve la página que lo envía.
        return webpay.url_api() + '/api/v1/pagos/webpay/' + quote(sesion_id, safe='') + '/ir'
    base = getenv('SALVABOLSA_PASARELA_URL', 'https://certificacion.pasarela.example/checkout')
    return base.rstrip('/') + '/' + quote(sesion_id, safe='')


def crear_sesion(*, pago_id, idempotencia, numero_pedido, monto, vence_at, url_retorno):
    if getenv('SALVABOLSA_PASARELA') == 'transbank':
        try:
            token = webpay.crear(pago_id=pago_id, numero_pedido=numero_pedido, monto=monto)
            return SesionExterna(token, url_sesion(token, webpay.TRANSBANK))
        except webpay.ErrorWebpay:
            raise ErrorPasarela('Pasarela no disponible.') from None
    if getenv('SALVABOLSA_PASARELA') != 'simulador':
        raise ErrorPasarela('Pasarela no disponible.')
    sesion_id = 'ps_' + sha256(str(idempotencia).encode('ascii')).hexdigest()
    return SesionExterna(sesion_id, url_sesion(sesion_id))


def reembolsar(*, pago_id, idempotencia, monto, proveedor=PROVEEDOR, sesion_externa_id=None):
    if proveedor == webpay.TRANSBANK:
        # Se anula con el token del pago; hay un solo reembolso por pago.
        try:
            webpay.reembolsar(sesion_externa_id, monto)
        except webpay.ErrorWebpay:
            raise ErrorPasarela('Pasarela no disponible.') from None
        return f'tbk-reembolso:{pago_id}'
    if getenv('SALVABOLSA_PASARELA') != 'simulador':
        raise ErrorPasarela('Pasarela no disponible.')
    return 'rf_' + sha256(str(idempotencia).encode('ascii')).hexdigest()


def transferir(*, transferencia_id, idempotencia, monto, cuenta):
    # Webpay Plus no transfiere a cuentas de terceros: con Transbank, los retiros siguen simulados.
    if getenv('SALVABOLSA_PASARELA') not in ('simulador', 'transbank'):
        raise ErrorPasarela('Pasarela no disponible.')
    return 'tr_' + sha256(str(idempotencia).encode('ascii')).hexdigest()
