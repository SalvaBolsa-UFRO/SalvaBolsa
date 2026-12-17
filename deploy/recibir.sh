#!/usr/bin/env bash
set -euo pipefail

# La clave pública determina el componente. SSH solo entrega el hash del commit.
case "${1:-}" in
  backend) servicios=(api planificador) ;;
  frontend) servicios=(web) ;;
  *) echo "Componente desconocido." >&2; exit 2 ;;
esac
sha=${SSH_ORIGINAL_COMMAND:-}
if [[ ! "$sha" =~ ^[0-9a-f]{40}$ ]]; then
  echo "Se esperaba el SHA del commit." >&2
  exit 2
fi

cd "$(dirname "$0")"
imagen="salvabolsa-$1"
candidata="$imagen:$sha"
actual="$imagen:actual"
compose=(docker compose -f compose.yaml)

# Los dos repositorios pueden publicar al mismo tiempo en la misma VPS.
exec 9<compose.yaml
flock -w 300 9
"${compose[@]}" config --quiet
previa=$(docker image inspect --format '{{.Id}}' "$actual" 2>/dev/null || true)
docker image load --quiet
revision=$(docker image inspect --format '{{index .Config.Labels "org.opencontainers.image.revision"}}' "$candidata")
if [[ "$revision" != "$sha" ]]; then
  echo "La imagen no corresponde al commit solicitado." >&2
  exit 1
fi

arrancar() {
  "${compose[@]}" up -d --wait --wait-timeout 100 --pull never --no-deps "${servicios[@]}"
}

nueva=$(docker image inspect --format '{{.Id}}' "$candidata")
if [[ -n "$previa" && "$previa" != "$nueva" ]]; then
  docker image tag "$previa" "$imagen:anterior"
fi
docker image tag "$candidata" "$actual"
docker image rm "$candidata" >/dev/null
if arrancar; then
  echo "$imagen desplegada en $sha."
else
  echo "Falló la verificación de $imagen en $sha." >&2
  if [[ -n "$previa" ]]; then
    docker image tag "$previa" "$actual"
    arrancar
    echo "Versión previa restaurada." >&2
  else
    "${compose[@]}" stop "${servicios[@]}"
    docker image tag "$actual" "$imagen:fallida"
    docker image rm "$actual" >/dev/null
    echo "Primer despliegue sin versión previa. Servicios detenidos." >&2
  fi
  exit 1
fi
