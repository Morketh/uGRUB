#!/bin/sh
set -eu

# Refuse to start without a configuration file: silently running an empty proxy
# DHCP server is indistinguishable from a broken one.
if [ ! -s /etc/dnsmasq.conf ]; then
    echo "ugrub-dnsmasq: /etc/dnsmasq.conf is missing or empty; mount the generated configuration" >&2
    exit 1
fi

exec dnsmasq --keep-in-foreground --log-dhcp --log-facility=-
