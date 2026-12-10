#!/bin/sh
set -eu
publisher=/home/victor/.config/linuxbr-publisher
repository=/home/victor/.local/share/linuxbr-publisher/repository
/usr/bin/python3 "$publisher/refresh.py"
/usr/bin/gpgv --keyring /usr/share/keyrings/linuxbr-archive-keyring.gpg "$repository/dists/trixie/InRelease"
/usr/bin/scp -q -i /home/victor/.ssh/linuxbr-publicacao -P 65002 "$repository/dists/trixie/Release" "$repository/dists/trixie/Release.gpg" u993309481@147.93.14.169:domains/homedeveloper.com.br/public_html/linuxbr/apt/preview/dists/trixie/
/usr/bin/scp -q -i /home/victor/.ssh/linuxbr-publicacao -P 65002 "$repository/dists/trixie/InRelease" u993309481@147.93.14.169:domains/homedeveloper.com.br/public_html/linuxbr/apt/preview/dists/trixie/InRelease.next
/usr/bin/ssh -n -i /home/victor/.ssh/linuxbr-publicacao -p 65002 u993309481@147.93.14.169 'mv domains/homedeveloper.com.br/public_html/linuxbr/apt/preview/dists/trixie/InRelease.next domains/homedeveloper.com.br/public_html/linuxbr/apt/preview/dists/trixie/InRelease'
