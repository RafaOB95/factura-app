#!/usr/bin/env bash
# Activa los avisos de la app de Android (Firebase Cloud Messaging).
# Necesita la llave de la cuenta de servicio de Firebase (un .json): Firebase → Configuración del proyecto →
# Cuentas de servicio → Generar nueva clave privada. La llave se queda solo en este servidor.
# Uso:  sudo bash /opt/factura/bot/servidor/activar-fcm.sh   y pega el contenido del .json; al final Ctrl+D
set -e
[ "$(id -u)" = 0 ] || { echo "Corre: sudo bash $0"; exit 1; }
echo "Pega el contenido completo del archivo .json de la cuenta de servicio y luego presiona Ctrl+D:"
umask 077
cat > /etc/factura-fcm.json.nuevo
python3 -c "import json,sys; d=json.load(open('/etc/factura-fcm.json.nuevo')); assert d.get('type')=='service_account' and d.get('project_id')" \
  || { rm -f /etc/factura-fcm.json.nuevo; echo "Eso no parece la llave de una cuenta de servicio. No cambié nada."; exit 1; }
mv /etc/factura-fcm.json.nuevo /etc/factura-fcm.json
chown root:factura /etc/factura-fcm.json; chmod 640 /etc/factura-fcm.json
sed -i '/^FCM_CUENTA=/d' /etc/factura.env
echo "FCM_CUENTA=/etc/factura-fcm.json" >> /etc/factura.env
systemctl restart factura-bot
echo "Listo: los avisos de Android quedaron activados."
