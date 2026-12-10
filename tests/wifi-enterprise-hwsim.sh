#!/bin/bash
set -euo pipefail

if [[ $EUID != 0 ]] || ! grep -Fwq 'linuxbr.wifi.qa=1' /proc/cmdline; then
    echo 'Use uma máquina virtual de ensaio com linuxbr.wifi.qa=1 e sem placa de rede externa.' >&2
    exit 2
fi

workspace=/run/linuxbr-wifi-qa
name=radius.qa.example.org
ssid='Linux BR Empresa QA'
install -d -o root -g freerad -m 0750 "$workspace"
ulimit -c 0
umask 077

systemctl stop NetworkManager.service wpa_supplicant.service hostapd.service freeradius.service
modprobe mac80211_hwsim radios=2
udevadm settle
mapfile -t interfaces < <(iw dev | awk '$1 == "Interface" { print $2 }' | sort)
[[ ${#interfaces[@]} == 2 ]]
ip link set "${interfaces[0]}" down
ip link set "${interfaces[0]}" name apqa
ip link set "${interfaces[1]}" down
ip link set "${interfaces[1]}" name staqa

dpkg-query -W linux-image-amd64 hostapd wpasupplicant freeradius network-manager dnsmasq-base
printf 'Módulo do kernel %s\n' "$(modinfo -n mac80211_hwsim)"

openssl req -x509 -newkey rsa:2048 -nodes -days 2 -subj '/CN=CA do laboratorio Linux BR' \
    -addext 'basicConstraints=critical,CA:TRUE' -addext 'keyUsage=critical,keyCertSign,cRLSign' \
    -addext 'subjectKeyIdentifier=hash' -keyout "$workspace/ca.key" -out "$workspace/ca.crt" \
    >"$workspace/openssl.log" 2>&1
openssl req -new -newkey rsa:2048 -nodes -subj "/CN=$name" \
    -keyout "$workspace/server.key" -out "$workspace/server.csr" >>"$workspace/openssl.log" 2>&1
cat >"$workspace/server.ext" <<EOF
basicConstraints=critical,CA:FALSE
keyUsage=critical,digitalSignature,keyEncipherment
extendedKeyUsage=serverAuth
authorityKeyIdentifier=keyid,issuer
subjectKeyIdentifier=hash
subjectAltName=DNS:$name
EOF
openssl x509 -req -in "$workspace/server.csr" -CA "$workspace/ca.crt" -CAkey "$workspace/ca.key" \
    -CAcreateserial -days 1 -extfile "$workspace/server.ext" -out "$workspace/server.crt" \
    >>"$workspace/openssl.log" 2>&1
chgrp freerad "$workspace/"{server.key,server.crt,ca.crt}
chmod 0640 "$workspace/"{server.key,server.crt,ca.crt}
openssl verify -CAfile "$workspace/ca.crt" -verify_hostname "$name" "$workspace/server.crt"

cp -a /etc/freeradius/3.0 "$workspace/radius"
radius_conf="$workspace/radius"
radius_secret=$(openssl rand -hex 24)
user_secret=$(openssl rand -hex 24)
printf '%s\n' "$user_secret" >"$workspace/user-secret"
printf 'linuxbr-wifi-qa Cleartext-Password := "%s"\n' "$user_secret" >"$radius_conf/mods-config/files/authorize"
cat >"$radius_conf/clients.conf" <<EOF
client linuxbr-ap-qa {
    ipaddr = 127.0.0.1
    proto = udp
    secret = $radius_secret
    require_message_authenticator = yes
}
EOF
cat >"$radius_conf/mods-enabled/eap" <<EOF
eap {
    default_eap_type = peap
    timer_expire = 60
    tls-config tls-lab {
        private_key_file = $workspace/server.key
        certificate_file = $workspace/server.crt
        ca_file = $workspace/ca.crt
        tls_min_version = '1.2'
    }
    tls {
        tls = tls-lab
    }
    peap {
        tls = tls-lab
        default_eap_type = mschapv2
        virtual_server = inner-tunnel
    }
    ttls {
        tls = tls-lab
        default_eap_type = mschapv2
        virtual_server = inner-tunnel
    }
    mschapv2 {
    }
}
EOF
install -o freerad -g freerad -m 0640 /dev/null "$workspace/freeradius.log"
freeradius -C -d "$radius_conf" -l "$workspace/freeradius.log"
freeradius -f -d "$radius_conf" -l "$workspace/freeradius.log" &
radius_pid=$!

for _ in $(seq 20); do
    if ss -lunH 'sport = :1812' | grep -q ':1812'; then break; fi
    kill -0 "$radius_pid"
    sleep .25
done
ss -lunH 'sport = :1812' | grep -q ':1812'

cat >"$workspace/hostapd.conf" <<EOF
interface=apqa
driver=nl80211
ssid=$ssid
hw_mode=g
channel=1
ieee8021x=1
wpa=2
wpa_key_mgmt=WPA-EAP
rsn_pairwise=CCMP
auth_server_addr=127.0.0.1
auth_server_port=1812
auth_server_shared_secret=$radius_secret
EOF

hostapd -B -P "$workspace/hostapd.pid" -f "$workspace/hostapd.log" "$workspace/hostapd.conf"
ip address add 192.0.2.1/24 dev apqa
dnsmasq --keep-in-foreground --user=root --port=0 --bind-interfaces --interface=apqa \
    --dhcp-range=192.0.2.10,192.0.2.20,255.255.255.0,1h --dhcp-option=option:dns-server \
    --dhcp-leasefile="$workspace/dhcp.leases" >"$workspace/dnsmasq.log" 2>&1 &

install -d /run/NetworkManager/conf.d
printf '%s\n' '[keyfile]' 'unmanaged-devices=interface-name:apqa' > /run/NetworkManager/conf.d/99-linuxbr-wifi-qa.conf
systemctl start wpa_supplicant.service NetworkManager.service

set +e
python3 -B -u "$(dirname "$0")/wifi-enterprise-hwsim.py" "$workspace"
status=$?
set -e

journalctl --no-pager -u wpa_supplicant.service -o cat | grep -E 'CTRL-EVENT-EAP-(TLS-CERT-ERROR|METHOD|SUCCESS|FAILURE)' || true
[[ ! -f $workspace/hostapd.log ]] || grep -E 'AP-STA-(CONNECTED|DISCONNECTED)|AP-ENABLED|EAP-SUCCESS|EAP-FAILURE' "$workspace/hostapd.log" || true
exit "$status"
