"""Ida y vuelta del navegador con Webpay Plus. Sin sesión: el token de Transbank identifica el pago."""
import html
import secrets
from urllib.parse import urlsplit

from fastapi import APIRouter
from fastapi.responses import HTMLResponse, RedirectResponse

from app.integraciones import webpay
from app.servicios import pagos_webpay

router = APIRouter(prefix='/pagos/webpay', tags=['Reservas y Pagos'])

ESTILO = ('body{font-family:system-ui,sans-serif;background:#fbf7ef;color:#1f3d2b;display:grid;'
          'place-items:center;min-height:100vh;margin:0;text-align:center}'
          'main{max-width:22rem;padding:2rem}'
          'button,a{display:inline-block;margin-top:1rem;padding:.8rem 1.4rem;border:0;border-radius:999px;'
          'background:#1f3d2b;color:#fbf7ef;font:inherit;font-weight:600;text-decoration:none}')


def pagina(titulo, contenido, estado=200, politica=None, nonce=None):
    """Página mínima: sin recursos externos y sin guardarse en caché ni enviar Referer."""
    nonce = nonce or secrets.token_urlsafe(16)
    cabeceras = {'Cache-Control': 'no-store', 'Referrer-Policy': 'no-referrer',
                 'Content-Security-Policy': politica or f"default-src 'none'; style-src 'nonce-{nonce}'"}
    cuerpo = (f'<!doctype html><html lang="es"><head><meta charset="utf-8">'
              f'<meta name="viewport" content="width=device-width,initial-scale=1">'
              f'<title>{html.escape(titulo)} · SalvaBolsa</title><style nonce="{nonce}">{ESTILO}</style>'
              f'</head><body><main>{contenido}</main></body></html>')
    return HTMLResponse(cuerpo, status_code=estado, headers=cabeceras)


def volver(url):
    """Lleva al vecino a la página de resultado que pidió la web o la app al iniciar el pago."""
    if not url:
        return pagina('Pago terminado', '<h1>Este pago ya terminó</h1>'
                      '<p>Revisa el estado de tu pedido en Mis rescates.</p>')
    return RedirectResponse(url, status_code=303, headers={'Cache-Control': 'no-store'})


def no_encontrado():
    return pagina('Pago no encontrado', '<h1>No encontramos este pago</h1>'
                  '<p>Revisa el estado de tu pedido en Mis rescates.</p>', 404)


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
