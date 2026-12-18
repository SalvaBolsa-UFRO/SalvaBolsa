"""Ida y vuelta del navegador con Webpay Plus. Sin sesión: el token de Transbank identifica el pago."""
import html
import logging
from os import getenv
import secrets
from urllib.parse import parse_qsl, urlsplit

from fastapi import APIRouter, Request
from fastapi.responses import HTMLResponse, RedirectResponse
from starlette.concurrency import run_in_threadpool

from app.integraciones import webpay
from app.nucleo.configuracion import origenes_web
from app.nucleo.errores import ErrorAPI
from app.servicios import pagos_webpay, reembolsos

logger = logging.getLogger(__name__)

router = APIRouter(prefix='/pagos/webpay', tags=['Reservas y Pagos'])

ESTILO = ('body{font-family:system-ui,sans-serif;background:#fbf9f4;color:#1b1c19;display:grid;'
          'place-items:center;min-height:100vh;margin:0;text-align:center}'
          'main{max-width:22rem;padding:2rem}h1{color:#012d1d}'
          'button,a{display:inline-block;margin-top:1rem;padding:.8rem 1.4rem;border:0;border-radius:999px;'
          'background:#1b4332;color:#fbf9f4;font:inherit;font-weight:600;text-decoration:none}')


def pagina(titulo, contenido, estado=200, politica=None, nonce=None, cabeza=''):
    """Página mínima: sin recursos externos y sin guardarse en caché ni enviar Referer."""
    nonce = nonce or secrets.token_urlsafe(16)
    cabeceras = {'Cache-Control': 'no-store', 'Referrer-Policy': 'no-referrer',
                 'Content-Security-Policy': politica or f"default-src 'none'; style-src 'nonce-{nonce}'"}
    cuerpo = (f'<!doctype html><html lang="es"><head><meta charset="utf-8">'
              f'<meta name="viewport" content="width=device-width,initial-scale=1">'
              f'<title>{html.escape(titulo)} · SalvaBolsa</title><style nonce="{nonce}">{ESTILO}</style>{cabeza}'
              f'</head><body><main>{contenido}</main></body></html>')
    return HTMLResponse(cuerpo, status_code=estado, headers=cabeceras)


def rescates():
    """Enlace a Mis rescates en la web, para que el vecino no quede en una página de la API sin salida."""
    web = html.escape(getenv('SALVABOLSA_WEB_URL', 'http://localhost:5173').rstrip('/'))
    return f'<a href="{web}/vecino/rescates">Ir a Mis rescates</a>'


def de_la_web(url):
    """La URL pertenece a uno de los orígenes de la web (SALVABOLSA_WEB_ORIGINS, los mismos de CORS)."""
    partes = urlsplit(url)
    origen = f'{partes.scheme}://{partes.netloc}'.lower()
    return bool(partes.scheme and partes.netloc) and origen in {o.rstrip('/').lower() for o in origenes_web()}


def volver(url):
    """Lleva al vecino a la página de resultado que pidió la web o la app al iniciar el pago.

    Solo redirige a la web configurada o a la app: la API no sirve de trampolín hacia otros sitios.
    """
    if not url or (urlsplit(url).scheme != 'salvabolsa' and not de_la_web(url)):
        return pagina('Pago terminado', '<h1>Este pago ya terminó</h1>'
                      '<p>Revisa el estado de tu pedido en Mis rescates.</p>' + rescates())
    if urlsplit(url).scheme == 'salvabolsa':
        # Chrome puede bloquear un 303 a un esquema propio sin un toque del usuario: se ofrece el enlace.
        destino = html.escape(url)
        return pagina('Volver a SalvaBolsa', '<h1>Vuelve a SalvaBolsa</h1>'
                      '<p>Ahí verás el resultado de tu pago.</p>'
                      f'<a href="{destino}">Volver a SalvaBolsa</a>',
                      cabeza=f'<meta http-equiv="refresh" content="0;url={destino}">')
    return RedirectResponse(url, status_code=303, headers={'Cache-Control': 'no-store'})


def no_encontrado():
    return pagina('Pago no encontrado', '<h1>No encontramos este pago</h1>'
                  '<p>Revisa el estado de tu pedido en Mis rescates.</p>' + rescates(), 404)


@router.get('/{token}/ir', operation_id='irAWebpay', response_class=HTMLResponse,
            openapi_extra={'security': []})
def ir_a_webpay(token: str):
    if not webpay.TOKEN.fullmatch(token):
        return no_encontrado()
    pago = pagos_webpay.pago_por_token(token)
    if pago is None:
        return no_encontrado()
    if pago['estado'] not in ('CREADO', 'PENDIENTE'):
        return volver(pago['url_retorno'])
    # Webpay exige un POST con token_ws; la app y la web abren urlPago con GET.
    accion = webpay.url_formulario()
    origen = '{0.scheme}://{0.netloc}'.format(urlsplit(accion))
    nonce = secrets.token_urlsafe(16)
    politica = (f"default-src 'none'; script-src 'nonce-{nonce}'; style-src 'nonce-{nonce}'; "
                f"form-action {origen}")
    contenido = (f'<h1>Te llevamos a Webpay</h1><p>Paga con tu tarjeta en el sitio de Transbank.</p>'
                 f'<form method="post" action="{html.escape(accion)}">'
                 f'<input type="hidden" name="token_ws" value="{html.escape(token)}">'
                 f'<button type="submit">Ir a pagar</button></form>'
                 f'<script nonce="{nonce}">document.forms[0].submit()</script>')
    return pagina('Ir a pagar', contenido, politica=politica, nonce=nonce)


CAMPOS_RETORNO = ('token_ws', 'TBK_TOKEN', 'TBK_ORDEN_COMPRA', 'TBK_ID_SESION', 'TBK_ID_SESSION')
PARAMETROS_RETORNO = [{'name': campo, 'in': 'query', 'required': False, 'schema': {'type': 'string'}}
                      for campo in CAMPOS_RETORNO]
RESPUESTAS_RETORNO = {
    200: {'description': 'Con urlRetorno salvabolsa://, página con el enlace que abre la app.',
          'content': {'text/html': {'schema': {'type': 'string'}}}},
    303: {'description': 'Redirige a la urlRetorno con que se inició el pago.'},
    400: {'description': 'Parámetros que no corresponden a una vuelta de Webpay.',
          'content': {'text/html': {'schema': {'type': 'string'}}}},
    404: {'description': 'Token sin pago de Transbank.', 'content': {'text/html': {'schema': {'type': 'string'}}}},
}


def vuelta_invalida():
    return pagina('Vuelta inválida', '<h1>No pudimos identificar el pago</h1>'
                  '<p>Revisa el estado de tu pedido en Mis rescates.</p>' + rescates(), 400)


async def responder_retorno(parametros):
    try:
        url = await run_in_threadpool(pagos_webpay.retorno, parametros)
    except ErrorAPI as exc:
        if exc.estado == 404:
            return no_encontrado()
        return vuelta_invalida()
    except Exception:
        logger.error('Webpay: falló la vuelta del vecino.')
        return pagina('Pago en revisión', '<h1>Estamos revisando tu pago</h1>'
                      '<p>Revisa el estado de tu pedido en Mis rescates en unos minutos.</p>' + rescates(), 500)
    try:
        # Igual que el webhook: un pago tardío puede dejar un reembolso listo para enviar.
        await run_in_threadpool(reembolsos.enviar_pendientes, 1)
    except Exception:
        pass
    return volver(url)


@router.get('/retorno', operation_id='volverDeWebpay', status_code=303, response_class=HTMLResponse,
            responses=RESPUESTAS_RETORNO, openapi_extra={'security': [], 'parameters': PARAMETROS_RETORNO})
async def volver_de_webpay(request: Request):
    return await responder_retorno(dict(request.query_params))


@router.post('/retorno', operation_id='volverDeWebpayPost', status_code=303, response_class=HTMLResponse,
             responses=RESPUESTAS_RETORNO, openapi_extra={'security': [], 'requestBody': {
                 'required': False, 'content': {'application/x-www-form-urlencoded': {'schema': {
                     'type': 'object', 'properties': {c: {'type': 'string'} for c in CAMPOS_RETORNO}}}}}})
async def volver_de_webpay_post(request: Request):
    # Webpay envía un formulario chico: se lee sin python-multipart y con límites.
    if request.headers.get('content-type', '').split(';')[0].strip() != 'application/x-www-form-urlencoded':
        return vuelta_invalida()
    cuerpo = await request.body()
    try:
        if len(cuerpo) > 4096:
            raise ValueError()
        formulario = parse_qsl(cuerpo.decode('utf-8'), max_num_fields=10)
    except (UnicodeDecodeError, ValueError):
        return vuelta_invalida()
    return await responder_retorno(dict(request.query_params) | dict(formulario))
