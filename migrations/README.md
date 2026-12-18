# Cambios de base de datos

Para un cambio de esquema agrega un archivo UTF-8 en esta carpeta, por ejemplo
`004_alias_usuario.sql`. Usa tres dígitos consecutivos, guion bajo y una descripción
en minúsculas. Conserva los archivos anteriores y `db/SalvaBolsa_PostgreSQL.sql`.
Si dos ramas usan el mismo número, renumera el cambio pendiente antes del merge.

```sql
ALTER TABLE salvabolsa.usuarios ADD COLUMN alias text;
```

Usa nombres con el esquema `salvabolsa`. El migrador abre una transacción para el
lote y registra los archivos en `salvabolsa.migraciones`. Omite comandos de psql,
control de transacciones y operaciones que exigen ejecutarse fuera de una transacción
como `CREATE INDEX CONCURRENTLY`. Los tres SQL originales conservan su envoltura
`BEGIN;` y `COMMIT;` para instalaciones antiguas. El migrador la retira al ejecutarlos.

## Probar en desarrollo

Con las dependencias instaladas, configura `PG*` para una base local con el
[esquema base](../docs/instalacion.md). Desde la raíz usa el Python del entorno virtual.

```bash
python -m app.migraciones plan
python -m app.migraciones aplicar
python -m app.migraciones plan
```

El primer comando calcula el plan sin escribir. El último devuelve `actual`
cuando no queda nada pendiente. Para un plan `revision:…`, revisa los SQL y,
solo en desarrollo, pasa el identificador completo en `--aprobar` al aplicar.
En la VPS sigue el [procedimiento de aprobación y respaldo](../deploy/migraciones.md).

El analizador de PostgreSQL permite automáticamente tablas sencillas nuevas
y columnas opcionales sin restricciones. Los demás cambios, incluidos índices,
borrados, actualizaciones, funciones y cambios de tipo, requieren revisión.
La clasificación ayuda a revisar el SQL y presupone código de confianza en `main`.
Para retirar una columna, despliega primero una versión que deje de usarla.
Cuando sea compatible con la versión de recuperación, retírala en otra entrega.

El historial compara la versión, el nombre y SHA-256 del texto normalizado a LF.
Si difiere, recupera el archivo original y escribe otra migración correctiva.
El migrador toma un bloqueo asesor de PostgreSQL y limita la espera de bloqueos
a 5 segundos y la duración de cada sentencia a 120 segundos.

GitHub Actions aplica el catálogo completo en PostgreSQL desechable, con aprobación
limitada a esa base. Para repetir las pruebas de integración del migrador configura
`SALVA_TEST_MIGRACIONES=1` y ejecuta `python -m pytest tests/test_migraciones.py`
contra un servidor de pruebas con permiso `CREATEDB`. Cada prueba crea y elimina
su propia base. Las pruebas del receptor en Linux usan un doble de Docker.

## 001. Fechas de plantillas

Al crear o consultar una plantilla, la API devuelve creadaEn y actualizadaEn. La migración
001_fechas_plantillas.sql añade su origen a salvabolsa.plantillas_bolsa.

| PostgreSQL | API | Comportamiento |
| --- | --- | --- |
| creada_at | creadaEn | Hora de la inserción, con zona. Se conserva en cada edición. |
| actualizada_at | actualizadaEn | Misma hora al insertar. Cambia al modificar datos o archivar. |

La migración es transaccional. Si ya existen plantillas se detiene para que
el equipo acuerde cómo recuperar las fechas históricas. PostgreSQL gestiona las
marcas de tiempo: los clientes omiten ambas al crear y las reciben al leer.

Para verificar la migración, usa la base exclusiva de pruebas y los comandos de la
[guía de instalación](../docs/instalacion.md#pruebas).
La prueba de integración revierte los registros de prueba al finalizar.

## 002. Idempotencia

Crea las reservas de idempotencia por usuario y operación, con vigencia de 24 horas.

## 003. Número de pedido

Crea `salvabolsa.pedidos_numero_seq`, iniciada después del mayor sufijo existente.
El servicio forma `P-AAAAMMDD-NNNN` con la fecha del servidor en America/Santiago
y un sufijo de al menos cuatro cifras. La secuencia no se reinicia cada día;
los rollbacks pueden dejar huecos. Aplicar una sola vez.
