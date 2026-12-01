FROM alpine:3.20

RUN apk add --no-cache tftp-hpa

EXPOSE 69/udp

# --secure confines access to the configured root; --foreground keeps the
# process in the foreground so the container runtime supervises it.
CMD ["/usr/sbin/in.tftpd", "--foreground", "--secure", "--user", "root", "--address", "0.0.0.0:69", "/srv/tftp"]
