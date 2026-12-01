FROM python:3.13-alpine

WORKDIR /srv

EXPOSE 8080

# Directory listing is intentional: the PXE client and operators both need to
# see what media and preseed files are actually being served.
CMD ["python3", "-m", "http.server", "8080", "--directory", "/srv"]
