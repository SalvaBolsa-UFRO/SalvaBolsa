from unittest.mock import MagicMock

import pytest

from app.integraciones import correo

DESTINO = "vecina@example.com"


@pytest.fixture
def smtp(monkeypatch):
    for clave in ("SALVABOLSA_CORREO_CONSOLA", "SALVABOLSA_WEB_URL"):
        monkeypatch.delenv(clave, raising=False)
    for clave, valor in {"HOST": "smtp.example.com", "PORT": "587", "USER": "usuario",
                        "PASSWORD": "secreto", "FROM": "SalvaBolsa <salva@example.com>"}.items():
        monkeypatch.setenv("SALVABOLSA_SMTP_" + clave, valor)
    falso = MagicMock()
    monkeypatch.setattr(correo.smtplib, "SMTP", falso)

    def enviado():
        return falso.return_value.__enter__.return_value.send_message.call_args.args[0]
    return enviado


def partes(mensaje):
    texto = mensaje.get_body(preferencelist=("plain",)).get_content()
    html = mensaje.get_body(preferencelist=("html",)).get_content()
    imagenes = [p for p in mensaje.walk() if p.get_content_type() == "image/png"]
    return texto, html, imagenes


def test_verificacion_lleva_diseno_boton_y_logo(smtp):
    enlace = "https://salvabolsa.example/verificar-correo?token=vrf_abc"
    correo.enviar(DESTINO, "Confirma tu solicitud en Salva Bolsa",
                  "Abre este enlace para confirmar tu solicitud:\n" + enlace)
    mensaje = smtp()
    assert mensaje["Subject"] == "Verifica tu correo en SalvaBolsa"
    assert mensaje["To"] == DESTINO and mensaje["From"] == "SalvaBolsa <salva@example.com>"
    texto, html, imagenes = partes(mensaje)
    assert enlace in texto and "Verificar correo" in texto
    assert "¡Bienvenido a SalvaBolsa!" in html and "Verificar correo" in html
    assert f'href="{enlace}"' in html
    assert len(imagenes) == 1
    assert f'src="cid:{imagenes[0]["Content-ID"].strip("<>")}"' in html


def test_restablecer_password_usa_su_plantilla(smtp):
    enlace = "https://salvabolsa.example/restablecer-password?token=rst_abc"
    correo.enviar(DESTINO, "Confirma tu solicitud en Salva Bolsa",
                  "Abre este enlace para confirmar tu solicitud:\n" + enlace)
    mensaje = smtp()
    assert mensaje["Subject"] == "Restablece tu contraseña de SalvaBolsa"
    texto, html, _ = partes(mensaje)
    assert "Crear contraseña nueva" in html and enlace in texto


def test_bienvenida_comercio_apunta_a_la_web_configurada(smtp, monkeypatch):
    monkeypatch.setenv("SALVABOLSA_WEB_URL", "https://salvabolsa.example/")
    correo.enviar(DESTINO, "Bienvenido a Salva Bolsa",
                  "Tu cuenta de comercio está activa. Ya puedes publicar bolsas.")
    mensaje = smtp()
    assert mensaje["Subject"] == "¡Tu local ya está en SalvaBolsa!"
    _, html, _ = partes(mensaje)
    assert 'href="https://salvabolsa.example/entrar"' in html


def test_texto_desconocido_conserva_asunto_y_escapa_html(smtp):
    correo.enviar(DESTINO, "Aviso", "Hola <b>vecina</b>")
    mensaje = smtp()
    assert mensaje["Subject"] == "Aviso"
    texto, html, _ = partes(mensaje)
    assert "Hola <b>vecina</b>" in texto
    assert "Hola &lt;b&gt;vecina&lt;/b&gt;" in html and "<b>vecina</b>" not in html


def test_consola_sigue_mostrando_el_texto_original(monkeypatch, capsys):
    monkeypatch.delenv("SALVABOLSA_SMTP_HOST", raising=False)
    monkeypatch.setenv("SALVABOLSA_CORREO_CONSOLA", "1")
    correo.enviar(DESTINO, "Asunto", "Abre este enlace:\nhttp://localhost:5173/verificar-correo?token=t")
    salida = capsys.readouterr().out
    assert "Asunto: Asunto" in salida and "verificar-correo?token=t" in salida
