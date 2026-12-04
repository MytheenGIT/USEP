# Corporate CA bundle

`corp-ca.pem` holds the root certificates that the corporate network (Zscaler, UST) uses to inspect HTTPS traffic.
Docker builds copy it in so pip can verify PyPI downloads. It is a public CA certificate, not a secret.

Regenerate it on macOS (run from the repo root):

    (security find-certificate -a -c "Zscaler" -p; security find-certificate -a -c "UST" -p) > services/connectors/certs/corp-ca.pem
