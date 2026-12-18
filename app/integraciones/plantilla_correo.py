"""Diseño de los correos de SalvaBolsa: asunto, texto y HTML con logo y botón."""

import html
import re
from os import getenv
from pathlib import Path

LOGO = Path(__file__).with_name("recursos") / "logo.png"

VERDE_OSCURO = "#012d1d"
VERDE = "#1b4332"
NARANJA = "#ffb547"
CREMA = "#f8f6f1"
TEXTO = "#1f2a24"
SUAVE = "#5b6660"


def contenido(texto, asunto):
    """Elige asunto, título, párrafos y botón según el enlace o el texto recibido."""
    enlace = re.search(r"https?://\S+", texto)
    url = enlace.group(0) if enlace else None
    if url and "/restablecer-password" in url:
        return {
            "asunto": "Restablece tu contraseña de SalvaBolsa",
            "previa": "Crea una contraseña nueva para volver a entrar.",
            "titulo": "Restablece tu contraseña",
            "parrafos": [
                "Recibimos una solicitud para cambiar la contraseña de tu cuenta.",
                "Pulsa el botón para crear una nueva. Si no fuiste tú, ignora este "
                "correo: tu contraseña actual sigue funcionando.",
            ],
            "boton": "Crear contraseña nueva",
            "url": url,
        }
    if url and "/verificar-correo" in url:
        return {
            "asunto": "Verifica tu correo en SalvaBolsa",
            "previa": "Confirma tu correo para activar tu cuenta de SalvaBolsa.",
            "titulo": "¡Bienvenido a SalvaBolsa!",
            "parrafos": [
                "Gracias por sumarte. En SalvaBolsa los locales de Temuco y Padre "
                "Las Casas ofrecen bolsas sorpresa con comida que sobró del día, a "
                "mitad de precio o menos.",
                "Solo falta confirmar que este correo es tuyo. Pulsa el botón y "
                "tu cuenta quedará lista.",
            ],
            "boton": "Verificar correo",
            "url": url,
            "nota": "Si no creaste una cuenta en SalvaBolsa, ignora este correo.",
        }
    if "comercio está activa" in texto:
        web = getenv("SALVABOLSA_WEB_URL", "http://localhost:5173").rstrip("/")
        return {
            "asunto": "¡Tu local ya está en SalvaBolsa!",
            "previa": "Ya puedes publicar tu primera bolsa sorpresa.",
            "titulo": "¡Tu local ya está en SalvaBolsa!",
            "parrafos": [
                "Tu cuenta de comercio quedó activa. Desde hoy puedes convertir lo "
                "que sobra del día en ventas y ayudar a que menos comida termine "
                "en la basura.",
                "Guarda tus productos, publica una bolsa con su horario de retiro "
                "y los vecinos cercanos la verán al instante.",
            ],
            "boton": "Publicar mi primera bolsa",
            "url": web + "/entrar",
        }
    parrafos = [p for p in texto.replace(url or "", "").split("\n") if p.strip()]
    return {
        "asunto": asunto,
        "previa": parrafos[0] if parrafos else asunto,
        "titulo": asunto,
        "parrafos": parrafos,
        "boton": "Abrir SalvaBolsa" if url else None,
        "url": url,
    }


def cuerpo_texto(d):
    lineas = [d["titulo"], ""] + d["parrafos"]
    if d.get("url"):
        lineas += ["", f"{d.get('boton') or 'Enlace'}: {d['url']}"]
    if d.get("nota"):
        lineas += ["", d["nota"]]
    lineas += ["", "— Equipo SalvaBolsa"]
    return "\n".join(lineas)


def cuerpo_html(d, cid_logo=None):
    e = html.escape
    logo = (f'<td style="vertical-align:middle;padding-right:12px;"><img src="cid:{cid_logo}" '
            f'width="44" height="44" alt="" style="display:block;border-radius:10px;"></td>'
            if cid_logo else "")
    parrafos = "".join(
        f'<p style="margin:0 0 16px;font-size:16px;line-height:1.6;color:{TEXTO};">{e(p)}</p>'
        for p in d["parrafos"]
    )
    boton = ""
    if d.get("boton") and d.get("url"):
        boton = f"""
<table role="presentation" cellspacing="0" cellpadding="0" border="0" style="margin:8px 0 24px;">
  <tr><td style="border-radius:10px;background:{NARANJA};">
    <a href="{e(d['url'])}" style="display:inline-block;padding:14px 28px;font-family:Arial,Helvetica,sans-serif;font-size:16px;font-weight:bold;color:{VERDE_OSCURO};text-decoration:none;border-radius:10px;">{e(d['boton'])}</a>
  </td></tr>
</table>
<p style="margin:0 0 8px;font-size:13px;line-height:1.5;color:{SUAVE};">¿El botón no funciona? Copia este enlace en tu navegador:</p>
<p style="margin:0 0 16px;font-size:13px;line-height:1.5;word-break:break-all;"><a href="{e(d['url'])}" style="color:{VERDE};">{e(d['url'])}</a></p>"""
    nota = ""
    if d.get("nota"):
        nota = f'<p style="margin:16px 0 0;font-size:13px;line-height:1.5;color:{SUAVE};">{e(d["nota"])}</p>'
    return f"""<!DOCTYPE html>
<html lang="es">
<head><meta charset="utf-8"><meta name="viewport" content="width=device-width">
<title>{e(d['asunto'])}</title></head>
<body style="margin:0;padding:0;background:{CREMA};font-family:Arial,Helvetica,sans-serif;">
<div style="display:none;max-height:0;overflow:hidden;">{e(d['previa'])}</div>
<table role="presentation" width="100%" cellspacing="0" cellpadding="0" border="0" style="background:{CREMA};">
<tr><td align="center" style="padding:32px 16px;">
  <table role="presentation" width="100%" cellspacing="0" cellpadding="0" border="0" style="max-width:560px;">
    <tr><td style="padding:0 0 20px;">
      <table role="presentation" cellspacing="0" cellpadding="0" border="0"><tr>
        {logo}
        <td style="vertical-align:middle;font-family:Georgia,'Times New Roman',serif;font-size:24px;color:{VERDE_OSCURO};">SalvaBolsa</td>
      </tr></table>
    </td></tr>
    <tr><td style="background:#ffffff;border:1px solid #e6e1d6;border-radius:16px;padding:32px;">
      <h1 style="margin:0 0 16px;font-family:Georgia,'Times New Roman',serif;font-size:28px;line-height:1.25;color:{VERDE_OSCURO};font-weight:normal;">{e(d['titulo'])}</h1>
      {parrafos}{boton}{nota}
    </td></tr>
    <tr><td style="padding:20px 8px 0;font-size:12px;line-height:1.6;color:{SUAVE};text-align:center;">
      SalvaBolsa · Comida rica a mejor precio, menos desperdicio.<br>
      Temuco y Padre Las Casas, Chile.<br>
      Recibes este correo porque se usó tu dirección en SalvaBolsa.
    </td></tr>
  </table>
</td></tr>
</table>
</body>
</html>"""
