#!/usr/bin/env bash
# Activa el "doctor": cuando el bot no puede resolver algo solo, abre una sesión de Claude Code en este
# servidor, corrige la receta o el código y deja un Pull Request en GitHub. Avisos al celular con ntfy.
# Uso:  sudo bash /opt/factura/bot/servidor/activar-doctor.sh
set -e
[ "$(id -u)" = 0 ] || { echo "Corre: sudo bash $0"; exit 1; }
DIR=/opt/factura
grep -q '^CLAUDE_CODE_OAUTH_TOKEN=' /etc/factura.env || { echo "Primero activa Claude: sudo bash $DIR/bot/servidor/activar-pro.sh"; exit 1; }

echo "Pega el token de GitHub (empieza con github_pat_). No se mostrará:"
read -rs GH; echo
case "$GH" in github_pat_*|ghp_*) ;; *) echo "Eso no parece un token de GitHub. No cambié nada."; exit 1;; esac
code=$(curl -s -o /dev/null -w '%{http_code}' -H "Authorization: Bearer $GH" https://api.github.com/repos/RafaOB95/factura-app)
[ "$code" = 200 ] || { echo "GitHub no aceptó el token (HTTP $code). Revisa que tenga acceso a factura-app."; exit 1; }

TEMA=$(grep '^NTFY_TOPIC=' /etc/factura.env | cut -d= -f2)
[ -n "$TEMA" ] || TEMA="factura-$(openssl rand -hex 8)"
sed -i '/^GITHUB_TOKEN=/d;/^NTFY_TOPIC=/d' /etc/factura.env
echo "GITHUB_TOKEN=$GH" >> /etc/factura.env
echo "NTFY_TOPIC=$TEMA" >> /etc/factura.env
chmod 600 /etc/factura.env

# El tema también lo usa Supabase para avisar si el bot deja de dar señales
set -a; . /etc/factura.env; set +a
sudo -E -u factura "$DIR/venv/bin/python" - <<PY
import os, psycopg
with psycopg.connect(os.environ["DATABASE_URL"], autocommit=True) as c:
    c.execute("insert into app_config values ('ntfy_topic', %s) on conflict (clave) do update set valor = excluded.valor", ("$TEMA",))
PY

curl -s -H "Title: Avisos del bot activados" -d "Aquí te llegarán las correcciones para aprobar y las alertas." "https://ntfy.sh/$TEMA" >/dev/null
systemctl restart factura-bot
echo
echo "Listo. En tu celular: instala la app 'ntfy', toca + y suscríbete a este tema:"
echo
echo "    $TEMA"
echo
echo "(Ya te mandé una notificación de prueba: debe aparecer al suscribirte.)"
