#!/usr/bin/env bash
# Instala el bot de facturación en un servidor Ubuntu 24.04 (Lightsail, Hetzner, etc.).
# Se corre una vez, como root, desde el "launch script" del servidor:
#   curl -fsSL https://raw.githubusercontent.com/RafaOB95/factura-app/main/bot/servidor/instalar.sh | bash
# Después, conectarse por SSH y correr:  sudo factura-config
set -euxo pipefail
exec > >(tee -a /var/log/factura-instalar.log) 2>&1

REPO=https://github.com/RafaOB95/factura-app.git
DIR=/opt/factura

# 1. Memoria de respaldo (el navegador del bot y el OCR juntos pueden pasar de 2 GB)
if [ ! -f /swapfile ]; then
  fallocate -l 2G /swapfile && chmod 600 /swapfile && mkswap /swapfile && swapon /swapfile
  echo '/swapfile none swap sw 0 0' >> /etc/fstab
fi

# 2. Paquetes del sistema
export DEBIAN_FRONTEND=noninteractive
apt-get update
apt-get install -y git python3-venv python3-pip tzdata
timedatectl set-timezone America/Mexico_City || true

# 3. Usuario sin privilegios y código
id factura >/dev/null 2>&1 || useradd -r -m -d /home/factura -s /usr/sbin/nologin factura
if [ -d "$DIR/.git" ]; then git -C "$DIR" pull --ff-only; else git clone --depth 1 "$REPO" "$DIR"; fi
chown -R factura:factura "$DIR"

# 4. Python, OCR y navegador
sudo -u factura python3 -m venv "$DIR/venv"
sudo -u factura "$DIR/venv/bin/pip" install --upgrade pip
sudo -u factura "$DIR/venv/bin/pip" install -r "$DIR/bot/requirements.txt"
"$DIR/venv/bin/python" -m playwright install-deps chromium
sudo -u factura "$DIR/venv/bin/python" -m playwright install chromium

# 5. Configuración (las llaves NO van aquí: se piden con factura-config)
touch /etc/factura.env && chmod 600 /etc/factura.env && chown root:root /etc/factura.env

cat > /usr/local/bin/factura-config <<'EOF'
#!/usr/bin/env bash
# Pide las llaves de Supabase y arranca el bot.
set -e
[ "$(id -u)" = 0 ] || { echo "Corre: sudo factura-config"; exit 1; }
echo "Pega la cadena de conexión (Supabase → Connect → Session pooler). Empieza con postgresql://"
read -r DB
echo "Pega la service_role key (Supabase → Project Settings → API keys). No se mostrará."
read -rs KEY; echo
cat > /etc/factura.env <<CFG
DATABASE_URL=$DB
SUPABASE_URL=https://cfvpgyxloxdrdsgpgqnn.supabase.co
SUPABASE_SERVICE_ROLE_KEY=$KEY
PYTHONUNBUFFERED=1
CFG
chmod 600 /etc/factura.env
systemctl enable --now factura-bot
systemctl restart factura-bot
sleep 5
systemctl --no-pager status factura-bot | head -15
echo; echo "Listo. Para ver qué hace el bot: sudo journalctl -u factura-bot -f"
EOF
chmod 755 /usr/local/bin/factura-config

# 6. Servicio: arranca solo, se reinicia si falla y baja la última versión al arrancar
cat > /etc/systemd/system/factura-bot.service <<EOF
[Unit]
Description=Bot de facturacion
After=network-online.target
Wants=network-online.target
ConditionPathExists=/etc/factura.env

[Service]
User=factura
WorkingDirectory=$DIR/bot
EnvironmentFile=/etc/factura.env
ExecStartPre=-/usr/bin/git -C $DIR pull --ff-only
ExecStart=$DIR/venv/bin/python -m backend.worker --pausa 5
Restart=always
RestartSec=10

[Install]
WantedBy=multi-user.target
EOF

# Actualización diaria del código (3 a.m.)
cat > /etc/cron.d/factura-actualizar <<'EOF'
0 3 * * * root systemctl restart factura-bot
EOF

systemctl daemon-reload
# Solo arranca si ya hay llaves
grep -q DATABASE_URL /etc/factura.env && systemctl enable --now factura-bot || true
echo "INSTALACION TERMINADA. Ahora: sudo factura-config"
