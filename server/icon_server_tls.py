"""HTTPS icon server with self-managed, end-entity certificate.

Why TLS: the plugin store only paints an icon whose URL starts with "https://"
(renderer check: `function uD(e){return typeof e==='string'&&e.startsWith('https://')}`).

Why generate the certificate here instead of shipping one: a private key must
never travel inside a plugin bundle. On first run this module creates a
CA:FALSE leaf certificate for 127.0.0.1, installs it into the CurrentUser Root
store, and reuses it afterwards. Regeneration only happens when the existing
certificate is missing, unreadable, or not a leaf.

Route map (one listener, several plugins):
  /model-picker/icon-128.png   -> ../assets/
  /session-stats/icon-128.png  -> <session-stats icon dir>
"""

import datetime
import os
import ssl
import subprocess
import sys
import tempfile
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

HOST = "127.0.0.1"
PORT = int(os.environ.get("MODEL_PICKER_ICON_PORT") or 31218)

HERE = Path(__file__).resolve().parent
ASSETS = HERE.parent / "assets"

ROUTES = {
    "model-picker": ASSETS,
    "session-stats": Path(os.environ.get("MODEL_PICKER_STATS_ICONS") or r"E:\zcode-mcp\plugins\session-stats-icon"),
}

CERT = HERE / "icon-cert.pem"
KEY = HERE / "icon-key.pem"

_MIME = {".png": "image/png", ".svg": "image/svg+xml", ".ico": "image/x-icon"}

_OPENSSL = None


def log(msg: str) -> None:
    sys.stderr.write("[icon-https] " + msg + "\n")
    sys.stderr.flush()


def _find_openssl() -> str | None:
    global _OPENSSL
    if _OPENSSL is not None:
        return _OPENSSL or None
    cands = [
        r"D:\Git_Client\Git\mingw64\bin\openssl.exe",
        r"C:\Program Files\Git\mingw64\bin\openssl.exe",
        r"C:\Program Files\Git\usr\bin\openssl.exe",
    ]
    for c in cands:
        if Path(c).is_file():
            _OPENSSL = c
            return c
    import shutil

    w = shutil.which("openssl")
    _OPENSSL = w or ""
    return w


def cert_is_leaf() -> bool:
    """True when the stored certificate exists and is an end-entity cert."""
    if not CERT.is_file() or not KEY.is_file():
        return False
    try:
        out = subprocess.run(
            [_find_openssl(), "x509", "-in", str(CERT), "-noout", "-text"],
            capture_output=True, text=True, timeout=15,
        ).stdout
    except Exception:  # noqa: BLE001
        return False
    # A CA:TRUE cert can sign arbitrary domains; never reuse one for this.
    return "CA:FALSE" in out and "127.0.0.1" in out


def generate_cert() -> bool:
    openssl = _find_openssl()
    if not openssl:
        log("openssl not found; cannot generate certificate")
        return False

    cnf = f"""[req]
distinguished_name = dn
x509_extensions = v3_leaf
prompt = no
[dn]
CN = 127.0.0.1
[v3_leaf]
basicConstraints = critical, CA:FALSE
keyUsage = critical, digitalSignature, keyEncipherment
extendedKeyUsage = serverAuth
subjectAltName = IP:127.0.0.1
subjectKeyIdentifier = hash
"""
    with tempfile.NamedTemporaryFile("w", suffix=".cnf", delete=False, encoding="utf-8") as f:
        f.write(cnf)
        cfg = f.name
    try:
        r = subprocess.run(
            [
                openssl, "req", "-x509", "-newkey", "rsa:2048", "-nodes",
                "-keyout", str(KEY), "-out", str(CERT), "-days", "3650", "-config", cfg,
            ],
            capture_output=True, text=True, timeout=120,
        )
        if r.returncode != 0:
            log(f"openssl failed: {(r.stderr or '')[:200]}")
            return False
    finally:
        try:
            os.unlink(cfg)
        except OSError:
            pass

    # Restrict the private key to the current user.
    try:
        subprocess.run(
            ["powershell", "-NoProfile", "-Command",
             f"$f='{KEY}'; $a=Get-Acl $f; $a.SetAccessRuleProtection($true,$false);"
             "$a.Access|%{$a.RemoveAccessRule($_) | Out-Null};"
             "$m=[Security.Principal.WindowsIdentity]::GetCurrent().Name;"
             "$a.AddAccessRule((New-Object Security.AccessControl.FileSystemAccessRule($m,'Read','Allow')));"
             "Set-Acl -Path $f -AclObject $a"],
            capture_output=True, text=True, timeout=60,
        )
    except Exception:  # noqa: BLE001
        pass
    log("generated new leaf certificate for 127.0.0.1")
    return True


def ensure_trusted() -> None:
    """Install the certificate into CurrentUser\\Root if it is not there yet."""
    try:
        r = subprocess.run(
            ["powershell", "-NoProfile", "-Command",
             f"$c=New-Object System.Security.Cryptography.X509Certificates.X509Certificate2 '{CERT}';"
             "$s=New-Object System.Security.Cryptography.X509Certificates.X509Store 'Root','CurrentUser';"
             "$s.Open('ReadWrite');"
             "$exists = $s.Certificates | Where-Object { $_.Thumbprint -eq $c.Thumbprint };"
             "if (-not $exists) { $s.Add($c); 'added' } else { 'present' };"
             "$s.Close()"],
            capture_output=True, text=True, timeout=60,
        )
        log(f"trust: {(r.stdout or '').strip() or (r.stderr or '').strip()[:120]}")
    except Exception as e:  # noqa: BLE001
        log(f"trust check failed: {e}")


def _resolve(raw: str) -> Path | None:
    parts = raw.lstrip("/").split("/", 1)
    if len(parts) != 2:
        return None
    plugin, rest = parts
    root = ROUTES.get(plugin)
    if root is None or not root.exists():
        return None
    root = root.resolve()
    target = (root / rest).resolve()
    try:
        target.relative_to(root)
    except ValueError:
        return None
    return target if target.is_file() else None


class Handler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"

    def do_GET(self):  # noqa: N802
        name = self.path.lstrip("/").split("?")[0] or "model-picker/icon-128.png"
        target = _resolve(name)
        if target is None:
            self.send_error(404, "not found")
            return
        data = target.read_bytes()
        self.send_response(200)
        self.send_header("Content-Type", _MIME.get(target.suffix.lower(), "application/octet-stream"))
        self.send_header("Content-Length", str(len(data)))
        self.send_header("Cache-Control", "public, max-age=86400")
        self.send_header("Access-Control-Allow-Origin", "*")
        self.end_headers()
        self.wfile.write(data)

    def log_message(self, fmt, *args):  # noqa: N802
        pass


def start():
    if not cert_is_leaf():
        if not generate_cert():
            return None
    ensure_trusted()

    try:
        srv = ThreadingHTTPServer((HOST, PORT), Handler)
    except OSError as e:
        log(f"bind {HOST}:{PORT} failed (already running?): {e}")
        return None

    ctx = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
    ctx.load_cert_chain(str(CERT), str(KEY))
    srv.socket = ctx.wrap_socket(srv.socket, server_side=True)
    threading.Thread(target=srv.serve_forever, name="icon-https", daemon=True).start()
    log(f"listening https://{HOST}:{PORT}")
    return srv


if __name__ == "__main__":
    s = start()
    if s is None:
        sys.exit(1)
    try:
        threading.Event().wait()
    except KeyboardInterrupt:
        s.shutdown()
