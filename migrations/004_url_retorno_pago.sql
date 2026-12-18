-- A qué página vuelve el vecino después de pagar: la web o la app (salvabolsa://).
ALTER TABLE salvabolsa.pagos ADD COLUMN url_retorno text;
