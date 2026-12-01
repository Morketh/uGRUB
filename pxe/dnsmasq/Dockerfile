FROM alpine:3.20

RUN apk add --no-cache dnsmasq

# Foreground mode so the container supervises the process.
COPY entrypoint.sh /entrypoint.sh
RUN chmod 0755 /entrypoint.sh

ENTRYPOINT ["/entrypoint.sh"]
