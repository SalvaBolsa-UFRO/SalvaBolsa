from email.message import EmailMessage
from email.utils import make_msgid
from os import getenv
import smtplib
import ssl

from app.integraciones import plantilla_correo


def enviar(destinatario, asunto, texto):
    host = getenv("SALVABOLSA_SMTP_HOST")
    if not host:
        if getenv("SALVABOLSA_CORREO_CONSOLA") == "1":
            print(f"Para: {destinatario}\nAsunto: {asunto}\n\n{texto}")
            return
        raise RuntimeError("El envío de correo no está configurado.")
    d = plantilla_correo.contenido(texto, asunto)
    mensaje = EmailMessage()
    mensaje["From"] = getenv("SALVABOLSA_SMTP_FROM") or getenv("SALVABOLSA_SMTP_USER")
    mensaje["To"] = destinatario
    mensaje["Subject"] = d["asunto"]
    mensaje["Content-Language"] = "es"
    mensaje.set_content(plantilla_correo.cuerpo_texto(d))
    logo = plantilla_correo.LOGO.read_bytes() if plantilla_correo.LOGO.is_file() else None
    cid = make_msgid(domain="salvabolsa.cl")
    mensaje.add_alternative(plantilla_correo.cuerpo_html(d, cid[1:-1] if logo else None), subtype="html")
    if logo:
        mensaje.get_payload()[1].add_related(logo, maintype="image", subtype="png",
                                             cid=cid, filename="salvabolsa.png")
    with smtplib.SMTP(host, int(getenv("SALVABOLSA_SMTP_PORT", "587")), timeout=10) as smtp:
        if getenv("SALVABOLSA_SMTP_TLS") != "0":
            smtp.starttls(context=ssl.create_default_context())
        usuario = getenv("SALVABOLSA_SMTP_USER")
        if usuario:
            smtp.login(usuario, getenv("SALVABOLSA_SMTP_PASSWORD", ""))
        smtp.send_message(mensaje)
