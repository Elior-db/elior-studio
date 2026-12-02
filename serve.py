#!/usr/bin/env python3
"""
ndi-cam helper server
---------------------
Serves sender.html / receiver.html / director.html, forwards camera streams to
MediaMTX, and relays director <-> camera messages (text, tally, intercom setup).
The video never goes through the message relay, so messages cannot affect the feed.

  http://localhost:8080   -> for OBS and other PCs (receiver)
  https://<your-ip>:8443  -> for phones (cameras need HTTPS)

Run MediaMTX first, then:   python serve.py
First run needs:            pip install cryptography   (makes the HTTPS certificate)
"""
import datetime, http.server, ipaddress, json, os, queue, re, socket, ssl, sys, threading, urllib.error, urllib.parse, urllib.request

ROOT = os.path.dirname(os.path.abspath(__file__))
MEDIAMTX = os.environ.get("MEDIAMTX", "http://127.0.0.1:8889")  # MediaMTX WebRTC port
HTTP_PORT, HTTPS_PORT = 8080, 8443
DATA_DIR = os.environ.get("ELIOR_DATA") or ROOT   # where the HTTPS certificate is kept
STUDIO_HOOKS = {}   # filled in by ELIOR Studio: status / quit / relay restart


def lan_ip():
    s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    try:
        s.connect(("10.255.255.255", 1))
        return s.getsockname()[0]
    except OSError:
        return "127.0.0.1"
    finally:
        s.close()


def ensure_cert(ip):
    os.makedirs(DATA_DIR, exist_ok=True)
    cert, key = os.path.join(DATA_DIR, f"cert-{ip}.pem"), os.path.join(DATA_DIR, f"key-{ip}.pem")
    if os.path.exists(cert) and os.path.exists(key):
        return cert, key
    try:
        from cryptography import x509
        from cryptography.x509.oid import NameOID
        from cryptography.hazmat.primitives import hashes, serialization
        from cryptography.hazmat.primitives.asymmetric import rsa
    except ImportError:
        return None
    k = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    name = x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, "ndi-cam")])
    now = datetime.datetime.now(datetime.timezone.utc)
    c = (x509.CertificateBuilder()
         .subject_name(name).issuer_name(name).public_key(k.public_key())
         .serial_number(x509.random_serial_number())
         .not_valid_before(now - datetime.timedelta(days=1))
         .not_valid_after(now + datetime.timedelta(days=825))
         .add_extension(x509.SubjectAlternativeName(
             [x509.DNSName("localhost"), x509.IPAddress(ipaddress.ip_address(ip))]), critical=False)
         .sign(k, hashes.SHA256()))
    with open(key, "wb") as f:
        f.write(k.private_bytes(serialization.Encoding.PEM,
                                serialization.PrivateFormat.TraditionalOpenSSL,
                                serialization.NoEncryption()))
    with open(cert, "wb") as f:
        f.write(c.public_bytes(serialization.Encoding.PEM))
    return cert, key


# ---------------------------------------------------------------- director <-> camera messaging
INFO = {"ip": "127.0.0.1", "httpPort": HTTP_PORT, "httpsPort": HTTPS_PORT, "https": False}
LOCK = threading.Lock()
CLIENTS = {}  # client id -> Client


class Client:
    def __init__(self, cid, role, cam):
        self.id, self.role, self.cam = cid, role, cam
        self.status = {}
        self.q = queue.Queue(maxsize=300)

    def push(self, event, data):
        try:
            self.q.put_nowait({"event": event, "data": data})
        except queue.Full:
            pass


def broadcast_roster():
    with LOCK:
        targets = list(CLIENTS.values())
    roster = [{"id": c.id, "role": c.role, "cam": c.cam, "status": c.status} for c in targets]
    for c in targets:
        c.push("roster", roster)


def route(to):
    with LOCK:
        cs = list(CLIENTS.values())
    if to == "cams":
        return [c for c in cs if c.role == "cam"]
    if to == "directors":
        return [c for c in cs if c.role == "director"]
    if to.startswith("cam:"):
        return [c for c in cs if c.role == "cam" and c.cam == to[4:]]
    return [c for c in cs if c.id == to]


class Handler(http.server.SimpleHTTPRequestHandler):
    def __init__(self, *a, **kw):
        super().__init__(*a, directory=ROOT, **kw)

    def log_message(self, fmt, *args):
        if self.path.startswith("/rtc/"):
            sys.stdout.write("%s %s -> %s\n" % (self.command, self.path, args[1] if len(args) > 1 else ""))

    def end_headers(self):
        self.send_header("Cache-Control", "no-store")
        super().end_headers()

    def _proxy(self):
        target = MEDIAMTX + "/" + self.path[len("/rtc/"):]
        length = int(self.headers.get("Content-Length") or 0)
        body = self.rfile.read(length) if length else None
        req = urllib.request.Request(target, data=body, method=self.command)
        if self.headers.get("Content-Type"):
            req.add_header("Content-Type", self.headers["Content-Type"])
        try:
            resp = urllib.request.urlopen(req, timeout=10)
        except urllib.error.HTTPError as e:
            resp = e
        except OSError:
            self.send_error(502, "Cannot reach MediaMTX - is it running?")
            return
        data = resp.read()
        self.send_response(resp.status if hasattr(resp, "status") else resp.code)
        self.send_header("Content-Type", resp.headers.get("Content-Type", "text/plain"))
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def _events(self):
        """Server-sent events stream: one per open sender/director page."""
        qs = urllib.parse.parse_qs(urllib.parse.urlparse(self.path).query)
        cid = re.sub(r"[^A-Za-z0-9_-]", "", (qs.get("id") or [""])[0])[:40]
        role = "director" if (qs.get("role") or [""])[0] == "director" else "cam"
        cam = re.sub(r"[^A-Za-z0-9_-]", "", (qs.get("cam") or ["cam1"])[0])[:24] or "cam1"
        if not cid:
            self.send_error(400, "missing id")
            return
        client = Client(cid, role, cam)
        with LOCK:
            CLIENTS[cid] = client
        self.send_response(200)
        self.send_header("Content-Type", "text/event-stream")
        self.send_header("X-Accel-Buffering", "no")
        self.end_headers()
        broadcast_roster()
        try:
            while True:
                try:
                    ev = client.q.get(timeout=3)
                    chunk = "event: %s\ndata: %s\n\n" % (ev["event"], json.dumps(ev["data"]))
                except queue.Empty:
                    chunk = ": ping\n\n"
                self.wfile.write(chunk.encode())
                self.wfile.flush()
        except (OSError, ValueError):
            pass
        finally:
            with LOCK:
                if CLIENTS.get(cid) is client:
                    del CLIENTS[cid]
            broadcast_roster()

    def _send(self):
        n = int(self.headers.get("Content-Length") or 0)
        if n > 65536:
            self.send_error(413)
            return
        try:
            msg = json.loads(self.rfile.read(n) or b"{}")
        except ValueError:
            self.send_error(400)
            return
        with LOCK:
            sender = CLIENTS.get(str(msg.get("from", "")))
        if not sender:
            self.send_error(403, "unknown client")
            return
        typ = re.sub(r"[^a-z-]", "", str(msg.get("type", "")).lower())[:24]
        data = msg.get("data") if isinstance(msg.get("data"), dict) else {}
        if typ == "status":
            sender.status = {k: data[k] for k in ("live", "battery") if k in data}
            broadcast_roster()
        else:
            payload = {"type": typ, "from": {"id": sender.id, "role": sender.role, "cam": sender.cam}, "data": data}
            for c in route(str(msg.get("to", ""))):
                c.push("msg", payload)
        self.send_response(204)
        self.send_header("Content-Length", "0")
        self.end_headers()

    def _local_only(self):
        if self.client_address[0] in ("127.0.0.1", "::1", "::ffff:127.0.0.1"):
            return True
        self.send_error(403, "ELIOR Studio controls are only available on the PC itself")
        return False

    def _json(self, obj, code=200):
        body = json.dumps(obj).encode()
        self.send_response(code)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def _studio_get(self):
        if not self._local_only():
            return
        path = urllib.parse.urlparse(self.path)
        if path.path == "/api/studio/status" and "status" in STUDIO_HOOKS:
            self._json(STUDIO_HOOKS["status"]())
        elif path.path == "/api/qr":
            text = (urllib.parse.parse_qs(path.query).get("text") or [""])[0][:300]
            try:
                import qrcode
                qr = qrcode.QRCode(border=0)
                qr.add_data(text)
                qr.make(fit=True)
                self._json({"matrix": [[1 if c else 0 for c in row] for row in qr.get_matrix()]})
            except Exception:
                self.send_error(501, "QR codes are not available")
        else:
            self.send_error(404)

    def _studio_post(self):
        if not self._local_only():
            return
        name = urllib.parse.urlparse(self.path).path.rsplit("/", 1)[-1]
        hook = STUDIO_HOOKS.get(name)
        if not hook:
            self.send_error(404)
            return
        self._json(hook() or {"ok": True})

    def do_GET(self):
        if self.path.startswith("/api/studio/") or self.path.startswith("/api/qr"):
            self._studio_get()
        elif self.path.startswith("/api/info"):
            body = json.dumps(INFO).encode()
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)
        elif self.path.startswith("/api/events"):
            self._events()
        elif self.path.startswith("/rtc/"):
            self._proxy()
        else:
            super().do_GET()

    def do_POST(self):
        if self.path.startswith("/api/studio/"):
            self._studio_post()
        elif self.path.startswith("/api/send"):
            self._send()
        elif self.path.startswith("/rtc/"):
            self._proxy()
        else:
            self.send_error(404)

    do_PATCH = do_DELETE = do_POST


def serve(server):
    threading.Thread(target=server.serve_forever, daemon=True).start()


def start(quiet=False):
    """Starts the HTTP (8080) and HTTPS (8443) servers in background threads."""
    out = (lambda *a, **k: None) if quiet else print
    ip = lan_ip()
    INFO["ip"] = ip
    http_srv = http.server.ThreadingHTTPServer(("0.0.0.0", HTTP_PORT), Handler)
    serve(http_srv)
    servers = [http_srv]
    out(f"\nReceiver (this PC / OBS):  http://localhost:{HTTP_PORT}/receiver.html?cam=cam1")
    out(f"Director (this PC):        http://localhost:{HTTP_PORT}/director.html")

    paths = ensure_cert(ip)
    if paths:
        INFO["https"] = True
        https_srv = http.server.ThreadingHTTPServer(("0.0.0.0", HTTPS_PORT), Handler)
        ctx = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
        ctx.load_cert_chain(*paths)
        https_srv.socket = ctx.wrap_socket(https_srv.socket, server_side=True, do_handshake_on_connect=False)
        serve(https_srv)
        servers.append(https_srv)
        out(f"Sender (open on phone):    https://{ip}:{HTTPS_PORT}/sender.html")
        out("  (the phone will show a certificate warning the first time - choose Advanced > Proceed)")
    else:
        out("\nPhones need HTTPS. Run:  pip install cryptography   then start this script again.")
    return {"ip": ip, "https": bool(paths), "servers": servers}


def snapshot():
    """Who is connected right now (used by the ELIOR Studio dashboard)."""
    with LOCK:
        cs = list(CLIENTS.values())
    cams = [{"cam": c.cam, "live": bool(c.status.get("live")), "battery": c.status.get("battery")} for c in cs if c.role == "cam"]
    return {"cameras": cams, "directors": sum(1 for c in cs if c.role == "director")}


if __name__ == "__main__":
    start()
    print("\nPress Ctrl+C to stop.\n")
    try:
        threading.Event().wait()
    except KeyboardInterrupt:
        pass
