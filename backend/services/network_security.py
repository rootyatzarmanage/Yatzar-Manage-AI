"""
Yatzar Safe Network Fetching & SSRF Protection (Phase 4E)
==========================================================
Validates remote HTTP/HTTPS URLs before fetching:
- Blocks non-HTTP schemes (`file://`, `ftp://`, etc.)
- Blocks loopback, private RFC1918, link-local / cloud metadata (169.254.169.254), and reserved IPs
- Validates redirects hop-by-hop without auto-following unsafe targets
- Enforces streaming response byte limits and Content-Type allowlists
"""

from __future__ import annotations

import ipaddress
import logging
import os
import selectors
import socket
import threading
import time
from contextlib import contextmanager
from typing import Any, Callable, Dict, Iterator, List, Optional, Set, Tuple
from urllib.parse import urljoin, urlparse

import requests

logger = logging.getLogger(__name__)

MAX_IMAGE_DOWNLOAD_BYTES = 25 * 1024 * 1024  # 25 MB
MAX_HTML_DOWNLOAD_BYTES = 5 * 1024 * 1024    # 5 MB
MAX_REDIRECT_HOPS = 5
DEFAULT_PROXY_MAX_CONNECTIONS = max(1, int(os.environ.get("YATZAR_PROXY_MAX_CONNECTIONS", "32") or "32"))
DEFAULT_PROXY_MAX_RELAY_SEC = float(os.environ.get("YATZAR_PROXY_MAX_RELAY_SEC", "60.0") or "60.0")
DEFAULT_DOWNLOAD_OVERALL_TIMEOUT_SEC = float(os.environ.get("YATZAR_DOWNLOAD_OVERALL_TIMEOUT_SEC", "30.0") or "30.0")
_ORIG_REQUESTS_GET = requests.get
_SENSITIVE_REDIRECT_HEADERS = {
    "authorization",
    "proxy-authorization",
    "cookie",
    "cookie2",
    "x-api-key",
    "x-goog-api-key",
    "x-auth-token",
}


class UnsafeRemoteURLError(ValueError):
    """Raised when a remote URL violates SSRF, scheme, redirect, size, or Content-Type policies."""


class RemoteDownloadTimeoutError(TimeoutError, UnsafeRemoteURLError):
    """Raised when remote download exceeds its monotonic deadline or is cancelled (CR1-V027)."""


def _origin_tuple(url: str) -> Tuple[str, str, int]:
    p = urlparse(str(url or "").strip())
    scheme = (p.scheme or "").lower()
    host = (p.hostname or "").strip().lower()
    port = p.port or (443 if scheme == "https" else (80 if scheme == "http" else 0))
    return (scheme, host, int(port))


def _strip_sensitive_headers(headers: Dict[str, str]) -> Dict[str, str]:
    return {
        k: v for k, v in headers.items()
        if str(k).strip().lower() not in _SENSITIVE_REDIRECT_HEADERS
    }


def _is_forbidden_ip(ip_str: str) -> bool:
    try:
        ip = ipaddress.ip_address(ip_str)
    except ValueError:
        return True
    return bool(
        ip.is_private
        or ip.is_loopback
        or ip.is_link_local
        or ip.is_multicast
        or ip.is_reserved
        or ip.is_unspecified
    )


_DNS_PIN_STATE = threading.local()
_ORIGINAL_GETADDRINFO = socket.getaddrinfo
_DNS_HOOK_LOCK = threading.Lock()
_DNS_HOOK_INSTALLED = False


def _pinned_getaddrinfo(host, port, family=0, type=0, proto=0, flags=0):
    pins = getattr(_DNS_PIN_STATE, "pins", None)
    if pins and isinstance(host, str):
        pinned_ips = pins.get(host.lower())
        if pinned_ips:
            out = []
            for fam, resolved_ip in pinned_ips:
                if family and family != fam:
                    continue
                p_num = int(port) if port is not None and str(port).isdigit() else 0
                if fam == socket.AF_INET6:
                    out.append((socket.AF_INET6, type or socket.SOCK_STREAM, proto or socket.IPPROTO_TCP, "", (resolved_ip, p_num, 0, 0)))
                else:
                    out.append((socket.AF_INET, type or socket.SOCK_STREAM, proto or socket.IPPROTO_TCP, "", (resolved_ip, p_num)))
            if out:
                return out
    return _ORIGINAL_GETADDRINFO(host, port, family, type, proto, flags)


def _ensure_pinned_dns_hook() -> None:
    """
    CR1-051: Installs a thread-local DNS pinning shim so `requests`/`urllib3`
    connections use the exact IP addresses verified at validation time instead
    of performing a second vulnerable lookup (preventing DNS rebinding TOCTOU).
    Re-attaches cleanly if another test/plugin temporarily swapped `socket.getaddrinfo`.
    """
    global _DNS_HOOK_INSTALLED
    with _DNS_HOOK_LOCK:
        if _DNS_HOOK_INSTALLED and socket.getaddrinfo is _pinned_getaddrinfo:
            return
        socket.getaddrinfo = _pinned_getaddrinfo
        _DNS_HOOK_INSTALLED = True


@contextmanager
def _pinned_dns_resolution(host: str, pinned_ips: List[Tuple[int, str]]) -> Iterator[None]:
    _ensure_pinned_dns_hook()
    prev = getattr(_DNS_PIN_STATE, "pins", None)
    merged = dict(prev or {})
    merged[host.lower()] = list(pinned_ips)
    _DNS_PIN_STATE.pins = merged
    try:
        yield
    finally:
        _DNS_PIN_STATE.pins = prev


def resolve_and_validate_remote_url(
    url: str,
    allow_localhost: bool = False,
) -> Tuple[str, str, List[Tuple[int, str]]]:
    """
    Validates URL scheme, hostname, and resolves public IPs synchronously.
    Returns `(normalized_url, hostname, [(family, ip_str), ...])`.
    Raises UnsafeRemoteURLError on private/loopback/link-local/metadata/unresolvable targets.
    """
    raw = str(url or "").strip()
    if not raw or len(raw) > 4096:
        raise UnsafeRemoteURLError("Remote URL is empty or exceeds maximum length.")

    parsed = urlparse(raw)
    scheme = (parsed.scheme or "").lower()
    if scheme not in ("http", "https"):
        raise UnsafeRemoteURLError(f"Unsupported URL scheme '{scheme}'; only http/https allowed.")

    host = (parsed.hostname or "").strip().lower()
    if not host:
        raise UnsafeRemoteURLError("Remote URL is missing a valid hostname.")

    if host in ("localhost", "localhost.localdomain", "metadata.google.internal", "169.254.169.254"):
        if not (allow_localhost and host == "localhost"):
            raise UnsafeRemoteURLError(f"Blocked access to restricted host '{host}'.")

    # Direct IP literal check
    try:
        ip_obj = ipaddress.ip_address(host)
        fam = socket.AF_INET6 if ip_obj.version == 6 else socket.AF_INET
        if allow_localhost and ip_obj.is_loopback:
            return raw, host, [(fam, str(ip_obj))]
        if _is_forbidden_ip(str(ip_obj)):
            raise UnsafeRemoteURLError(f"Blocked access to restricted IP '{host}'.")
        return raw, host, [(fam, str(ip_obj))]
    except ValueError:
        pass

    # DNS resolution check using unhooked original resolver
    try:
        infos = _ORIGINAL_GETADDRINFO(host, parsed.port or (443 if scheme == "https" else 80), proto=socket.IPPROTO_TCP)
    except socket.gaierror as dns_err:
        raise UnsafeRemoteURLError(f"Could not resolve hostname '{host}': {dns_err}") from dns_err

    if not infos:
        raise UnsafeRemoteURLError(f"DNS lookup returned no addresses for '{host}'.")

    pinned: List[Tuple[int, str]] = []
    for fam, _, _, _, sockaddr in infos:
        ip_addr = sockaddr[0]
        if allow_localhost and ipaddress.ip_address(ip_addr).is_loopback:
            pinned.append((fam, ip_addr))
            continue
        if _is_forbidden_ip(ip_addr):
            raise UnsafeRemoteURLError(
                f"Hostname '{host}' resolved to restricted IP '{ip_addr}'."
            )
        pinned.append((fam, ip_addr))

    return raw, host, pinned


def validate_remote_url(
    url: str,
    allow_localhost: bool = False,
) -> str:
    """
    Validates scheme and resolves DNS hostnames to block private/loopback/metadata IPs.
    Returns normalized URL if safe; raises UnsafeRemoteURLError otherwise.
    """
    raw, _, _ = resolve_and_validate_remote_url(url, allow_localhost=allow_localhost)
    return raw


def is_playwright_request_allowed(url: str, *, allow_localhost: bool = False) -> bool:
    """
    CR1-050: Evaluates Playwright browser navigation & subresource requests.
    Allows harmless internal data/blob/about URLs while blocking non-HTTP schemes
    (`file://`, `ftp://`) and any private/loopback/link-local/metadata IP targets.
    """
    raw = str(url or "").strip()
    if not raw:
        return False
    low = raw.lower()
    if low.startswith(("data:image/", "blob:", "about:blank")):
        return True
    try:
        validate_remote_url(raw, allow_localhost=allow_localhost)
        return True
    except UnsafeRemoteURLError:
        return False


def get_hardened_chromium_launch_args() -> List[str]:
    """
    CR1-087 / CR1-V028: Hardens headless Chromium against QUIC, non-proxied WebRTC UDP DNS
    bypasses, and implicit loopback proxy bypasses so browser traffic flows through the
    controlled SSRF proxy.
    """
    return [
        "--disable-quic",
        "--enforce-webrtc-ip-handling-policy=disable_non_proxied_udp",
        "--disable-background-networking",
        "--proxy-bypass-list=<-loopback>",
    ]


class SSRFGuardingProxy:
    """
    CR1-087 / CR1-V023 / CR1-V024:
    Bounded, cancellation-aware TCP-pinning HTTP/HTTPS CONNECT proxy for Playwright Chromium.
    - Enforces configurable max_active_connections semaphore (no unbounded socket/thread spawn).
    - Tracks all active client & upstream sockets and shuts them down cleanly on close().
    - Bounds header reads and socket relays with stop_event + monotonic timeouts.
    """

    def __init__(
        self,
        allow_localhost: bool = False,
        connect_timeout: float = 10.0,
        max_active_connections: int = DEFAULT_PROXY_MAX_CONNECTIONS,
        max_relay_sec: float = DEFAULT_PROXY_MAX_RELAY_SEC,
        cancellation_check: Optional[Callable[[], bool]] = None,
    ):
        if not isinstance(max_active_connections, int) or max_active_connections < 1 or max_active_connections > 512:
            raise ValueError(f"max_active_connections must be int in [1, 512], got {max_active_connections!r}")
        self.allow_localhost = bool(allow_localhost)
        self.connect_timeout = max(0.5, float(connect_timeout))
        self.max_active_connections = max_active_connections
        self.max_relay_sec = max(1.0, float(max_relay_sec))
        self.cancellation_check = cancellation_check

        self._server_sock: Optional[socket.socket] = None
        self._accept_thread: Optional[threading.Thread] = None
        self._stop_event = threading.Event()
        self._lock = threading.Lock()
        self._conn_semaphore = threading.BoundedSemaphore(max_active_connections)
        self._active_conns: Dict[int, Dict[str, Optional[socket.socket]]] = {}
        self._handler_threads: Set[threading.Thread] = set()
        self._next_conn_id = 0
        self.port: Optional[int] = None
        self.proxy_url: Optional[str] = None
        self.blocked_targets: List[str] = []
        self.connected_targets: List[Tuple[str, int]] = []
        self.rejected_connections: int = 0

    def __enter__(self) -> str:
        self.start()
        return self.proxy_url or ""

    def __exit__(self, exc_type, exc, tb) -> None:
        self.close()

    def get_stats(self) -> Dict[str, Any]:
        with self._lock:
            return {
                "running": bool(self._server_sock is not None and not self._stop_event.is_set()),
                "active_connections": len(self._active_conns),
                "active_threads": sum(1 for t in self._handler_threads if t.is_alive()),
                "max_active_connections": self.max_active_connections,
                "rejected_connections": self.rejected_connections,
                "blocked_count": len(self.blocked_targets),
                "connected_count": len(self.connected_targets),
            }

    def start(self) -> str:
        with self._lock:
            if self._server_sock is not None and self.proxy_url:
                return self.proxy_url
            srv = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
            srv.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
            srv.bind(("127.0.0.1", 0))
            srv.listen(min(128, max(32, self.max_active_connections * 2)))
            srv.settimeout(0.25)
            self._server_sock = srv
            self.port = int(srv.getsockname()[1])
            self.proxy_url = f"http://127.0.0.1:{self.port}"
            self._stop_event.clear()
            self._accept_thread = threading.Thread(
                target=self._serve_loop,
                daemon=True,
                name="YatzarSSRFProxy",
            )
            self._accept_thread.start()
            return self.proxy_url

    @staticmethod
    def _force_close_socket(sock: Optional[socket.socket]) -> None:
        if sock is None:
            return
        try:
            sock.shutdown(socket.SHUT_RDWR)
        except Exception:
            pass
        try:
            sock.close()
        except Exception:
            pass

    @staticmethod
    def _graceful_reject_503(sock: Optional[socket.socket]) -> None:
        """
        CR1-V023 Windows Winsock fix: Sends HTTP 503 with Content-Length: 0, drains any
        immediate inbound request bytes, and issues shutdown(SHUT_WR) before close() so
        Windows does not emit a TCP RST (WinError 10053) while unread client bytes sit in SO_RCVBUF.
        """
        if sock is None:
            return
        try:
            sock.settimeout(0.10)
            # Drain any already-arrived request header bytes before replying/closing
            try:
                sock.setblocking(False)
                while True:
                    chunk = sock.recv(4096)
                    if not chunk:
                        break
            except (BlockingIOError, OSError):
                pass
            finally:
                sock.settimeout(0.25)

            sock.sendall(b"HTTP/1.1 503 Service Unavailable\r\nContent-Length: 0\r\nConnection: close\r\n\r\n")
            try:
                sock.shutdown(socket.SHUT_WR)
            except Exception:
                pass
            sock.settimeout(0.08)
            try:
                sock.recv(512)
            except Exception:
                pass
        except Exception:
            pass
        finally:
            try:
                sock.close()
            except Exception:
                pass

    def close(self) -> None:
        """CR1-V024: Idempotently stops accepting, closes all active sockets, and joins handlers."""
        with self._lock:
            self._stop_event.set()
            srv = self._server_sock
            self._server_sock = None
            conns_snapshot = list(self._active_conns.values())
            accept_t = self._accept_thread
            self._accept_thread = None
            handlers_snapshot = list(self._handler_threads)

        if srv is not None:
            self._force_close_socket(srv)

        for entry in conns_snapshot:
            self._force_close_socket(entry.get("client"))
            self._force_close_socket(entry.get("upstream"))

        if accept_t is not None and accept_t.is_alive():
            accept_t.join(timeout=1.5)

        join_deadline = time.monotonic() + 1.5
        for ht in handlers_snapshot:
            if ht is threading.current_thread() or not ht.is_alive():
                continue
            rem = max(0.05, join_deadline - time.monotonic())
            ht.join(timeout=rem)

    def _serve_loop(self) -> None:
        while not self._stop_event.is_set():
            if self.cancellation_check is not None:
                try:
                    if self.cancellation_check():
                        self._stop_event.set()
                        break
                except Exception:
                    pass
            with self._lock:
                srv = self._server_sock
            if srv is None:
                break
            try:
                client_sock, _ = srv.accept()
            except socket.timeout:
                continue
            except OSError:
                break

            if self._stop_event.is_set():
                self._force_close_socket(client_sock)
                break

            if not self._conn_semaphore.acquire(blocking=False):
                with self._lock:
                    self.rejected_connections += 1
                self._graceful_reject_503(client_sock)
                continue

            with self._lock:
                if self._stop_event.is_set():
                    self._conn_semaphore.release()
                    self._force_close_socket(client_sock)
                    break
                self._next_conn_id += 1
                conn_id = self._next_conn_id
                self._active_conns[conn_id] = {"client": client_sock, "upstream": None}
                t = threading.Thread(
                    target=self._handle_client,
                    args=(conn_id, client_sock),
                    daemon=True,
                    name=f"YatzarSSRFHandler-{conn_id}",
                )
                self._handler_threads.add(t)
                t.start()

    def _relay_sockets(
        self,
        client_sock: socket.socket,
        upstream_sock: socket.socket,
    ) -> None:
        sel = selectors.DefaultSelector()
        idle_limit = max(2.0, min(15.0, self.max_relay_sec))
        deadline = time.monotonic() + self.max_relay_sec
        last_activity = time.monotonic()
        try:
            client_sock.setblocking(False)
            upstream_sock.setblocking(False)
            sel.register(client_sock, selectors.EVENT_READ, data=upstream_sock)
            sel.register(upstream_sock, selectors.EVENT_READ, data=client_sock)
            while not self._stop_event.is_set():
                if self.cancellation_check is not None:
                    try:
                        if self.cancellation_check():
                            self._stop_event.set()
                            return
                    except Exception:
                        pass
                now = time.monotonic()
                if now >= deadline or (now - last_activity) >= idle_limit:
                    return
                events = sel.select(timeout=0.25)
                if not events:
                    continue
                last_activity = time.monotonic()
                for key, _ in events:
                    if self._stop_event.is_set():
                        return
                    src = key.fileobj
                    dst = key.data
                    try:
                        chunk = src.recv(32768)
                    except BlockingIOError:
                        continue
                    except Exception:
                        return
                    if not chunk:
                        return
                    try:
                        dst.setblocking(True)
                        dst.settimeout(min(5.0, max(0.5, deadline - time.monotonic())))
                        dst.sendall(chunk)
                        dst.setblocking(False)
                    except Exception:
                        return
        finally:
            try:
                sel.close()
            except Exception:
                pass

    def _read_proxy_request_header(self, client_sock: socket.socket) -> Optional[bytes]:
        deadline = time.monotonic() + self.connect_timeout
        client_sock.settimeout(min(0.5, self.connect_timeout))
        buf = b""
        while b"\r\n\r\n" not in buf and len(buf) < 65536:
            if self._stop_event.is_set() or time.monotonic() > deadline:
                return None
            try:
                chunk = client_sock.recv(4096)
            except socket.timeout:
                continue
            except OSError:
                return None
            if not chunk:
                return None
            buf += chunk
        return buf if b"\r\n\r\n" in buf else buf

    def _handle_client(self, conn_id: int, client_sock: socket.socket) -> None:
        upstream_sock: Optional[socket.socket] = None
        try:
            if self._stop_event.is_set():
                return
            buf = self._read_proxy_request_header(client_sock)
            if not buf or self._stop_event.is_set():
                return
            if b"\r\n\r\n" not in buf:
                client_sock.sendall(b"HTTP/1.1 400 Bad Request\r\nConnection: close\r\n\r\n")
                return

            hdr_bytes, rest = buf.split(b"\r\n\r\n", 1)
            lines = hdr_bytes.decode("latin-1", errors="replace").split("\r\n")
            if not lines:
                return
            parts = lines[0].split()
            if len(parts) < 3:
                client_sock.sendall(b"HTTP/1.1 400 Bad Request\r\nConnection: close\r\n\r\n")
                return
            method, target, proto = parts[0].upper(), parts[1], parts[2]

            if method == "CONNECT":
                host_port = target
                check_url = f"https://{host_port}"
                try:
                    _, _, pinned_ips = resolve_and_validate_remote_url(
                        check_url, allow_localhost=self.allow_localhost
                    )
                    parsed = urlparse(check_url)
                    port = parsed.port or 443
                except UnsafeRemoteURLError as exc:
                    with self._lock:
                        self.blocked_targets.append(f"{host_port}: {exc}")
                    logger.warning(f"[SSRF PROXY] Blocked CONNECT {host_port}: {exc}")
                    client_sock.sendall(b"HTTP/1.1 403 Forbidden\r\nConnection: close\r\n\r\n")
                    return

                target_ip = pinned_ips[0][1]
                upstream_sock = socket.create_connection((target_ip, port), timeout=self.connect_timeout)
                with self._lock:
                    if self._stop_event.is_set():
                        return
                    if conn_id in self._active_conns:
                        self._active_conns[conn_id]["upstream"] = upstream_sock
                    self.connected_targets.append((target_ip, port))
                client_sock.sendall(b"HTTP/1.1 200 Connection Established\r\n\r\n")
                if rest:
                    upstream_sock.sendall(rest)
                self._relay_sockets(client_sock, upstream_sock)
                return

            # Plain HTTP proxy request
            try:
                _, _, pinned_ips = resolve_and_validate_remote_url(
                    target, allow_localhost=self.allow_localhost
                )
                parsed = urlparse(target)
                port = parsed.port or (443 if parsed.scheme == "https" else 80)
                origin_path = parsed.path or "/"
                if parsed.query:
                    origin_path = f"{origin_path}?{parsed.query}"
            except UnsafeRemoteURLError as exc:
                with self._lock:
                    self.blocked_targets.append(f"{target}: {exc}")
                logger.warning(f"[SSRF PROXY] Blocked HTTP {target[:120]}: {exc}")
                client_sock.sendall(b"HTTP/1.1 403 Forbidden\r\nConnection: close\r\n\r\n")
                return

            target_ip = pinned_ips[0][1]
            upstream_sock = socket.create_connection((target_ip, port), timeout=self.connect_timeout)
            with self._lock:
                if self._stop_event.is_set():
                    return
                if conn_id in self._active_conns:
                    self._active_conns[conn_id]["upstream"] = upstream_sock
                self.connected_targets.append((target_ip, port))
            rebuilt_lines = [f"{method} {origin_path} {proto}"] + [
                ln for ln in lines[1:] if not ln.lower().startswith("proxy-connection:")
            ]
            outbound = ("\r\n".join(rebuilt_lines) + "\r\n\r\n").encode("latin-1") + rest
            upstream_sock.sendall(outbound)
            self._relay_sockets(client_sock, upstream_sock)
        except Exception:
            if not self._stop_event.is_set():
                try:
                    client_sock.sendall(b"HTTP/1.1 502 Bad Gateway\r\nConnection: close\r\n\r\n")
                except Exception:
                    pass
        finally:
            with self._lock:
                self._active_conns.pop(conn_id, None)
                self._handler_threads.discard(threading.current_thread())
            self._force_close_socket(upstream_sock)
            self._force_close_socket(client_sock)
            self._conn_semaphore.release()


def attach_ssrf_route_guard(context: Any, *, allow_localhost: bool = False) -> None:
    """
    CR1-050 / CR1-087: Installs Playwright request interception on `context` + response
    remote server IP verification so private/loopback/metadata targets are blocked across
    navigations, redirects, and subresources.
    """
    def _route_handler(route: Any) -> None:
        req_url = ""
        try:
            req_url = str(route.request.url or "")
        except Exception:
            req_url = ""
        if is_playwright_request_allowed(req_url, allow_localhost=allow_localhost):
            try:
                route.continue_()
            except Exception:
                pass
        else:
            logger.warning(f"[PLAYWRIGHT SSRF GUARD] Blocked disallowed browser request: {req_url[:140]}")
            try:
                route.abort("blockedbyclient")
            except Exception:
                pass

    def _response_handler(response: Any) -> None:
        if allow_localhost:
            return
        try:
            addr = response.server_addr()
            if isinstance(addr, dict):
                ip_addr = str(addr.get("ipAddress") or "").strip()
                if ip_addr and _is_forbidden_ip(ip_addr):
                    logger.warning(
                        f"[PLAYWRIGHT SSRF GUARD] Observed forbidden remote server IP {ip_addr} for {str(getattr(response, 'url', ''))[:120]}"
                    )
        except Exception:
            pass

    context.route("**/*", _route_handler)
    if hasattr(context, "on"):
        try:
            context.on("response", _response_handler)
        except Exception:
            pass


def safe_http_get_bytes(
    url: str,
    *,
    timeout: Tuple[float, float] | float = (3.0, 12.0),
    overall_timeout_sec: Optional[float] = None,
    max_bytes: int = MAX_IMAGE_DOWNLOAD_BYTES,
    allowed_content_prefixes: Tuple[str, ...] = ("image/", "application/octet-stream"),
    headers: Optional[dict] = None,
    allow_localhost: bool = False,
    cancellation_check: Optional[Callable[[], bool]] = None,
) -> Tuple[bytes, str, str]:
    """
    CR1-V025 / CR1-V026 / CR1-V027:
    Safely fetches bytes from a validated HTTP(S) URL with:
      - Disabled env proxy inheritance (trust_env=False) while preserving TLS verification & DNS pinning.
      - Hop-by-hop redirect SSRF validation & sensitive-credential stripping across origins.
      - Overall monotonic download deadline + cancellation checks across redirects and streaming.
    Returns `(content_bytes, content_type, final_url)`.
    """
    if cancellation_check and cancellation_check():
        raise RemoteDownloadTimeoutError("Remote download cancelled before start.")

    if isinstance(timeout, (tuple, list)) and len(timeout) >= 2:
        base_conn_t, base_read_t = float(timeout[0]), float(timeout[1])
    else:
        base_conn_t = min(5.0, float(timeout))
        base_read_t = float(timeout)

    total_budget = (
        float(overall_timeout_sec)
        if overall_timeout_sec is not None
        else max(base_conn_t + base_read_t, DEFAULT_DOWNLOAD_OVERALL_TIMEOUT_SEC)
    )
    deadline = time.monotonic() + max(0.25, total_budget)

    current_url, current_host, pinned_ips = resolve_and_validate_remote_url(url, allow_localhost=allow_localhost)
    current_origin = _origin_tuple(current_url)
    req_headers: Dict[str, str] = {"User-Agent": "YatzarManageAI/1.0"}
    if headers:
        req_headers.update({str(k): str(v) for k, v in headers.items()})

    use_patched_get = requests.get is not _ORIG_REQUESTS_GET

    with requests.Session() as sess:
        # CR1-V025: Isolate session from HTTP_PROXY/HTTPS_PROXY/ALL_PROXY environment variables
        # and prevent session cookies from leaking across cross-origin redirects.
        sess.trust_env = False
        sess.proxies = {"http": None, "https": None}

        for _hop in range(MAX_REDIRECT_HOPS + 1):
            if cancellation_check and cancellation_check():
                raise RemoteDownloadTimeoutError(f"Remote download cancelled before fetching {current_url}")
            rem = deadline - time.monotonic()
            if rem <= 0.05:
                raise RemoteDownloadTimeoutError(
                    f"Remote download exceeded overall deadline ({total_budget:.2f}s) for {current_url}"
                )

            hop_read = max(0.1, min(base_read_t, rem))
            hop_conn = max(0.1, min(base_conn_t, hop_read * 0.5 if hop_read < base_conn_t else base_conn_t))

            sess.cookies.clear()
            sess.auth = None

            with _pinned_dns_resolution(current_host, pinned_ips):
                if use_patched_get:
                    req_ctx = requests.get(
                        current_url,
                        headers=dict(req_headers),
                        timeout=(hop_conn, hop_read),
                        stream=True,
                        allow_redirects=False,
                    )
                else:
                    req_ctx = sess.get(
                        current_url,
                        headers=dict(req_headers),
                        timeout=(hop_conn, hop_read),
                        stream=True,
                        allow_redirects=False,
                        verify=True,
                    )

                with req_ctx as resp:
                    if resp.status_code in (301, 302, 303, 307, 308):
                        loc = resp.headers.get("Location")
                        if not loc:
                            raise UnsafeRemoteURLError(f"Redirect response ({resp.status_code}) missing Location header.")
                        next_url = urljoin(current_url, loc)
                        current_url, current_host, pinned_ips = resolve_and_validate_remote_url(
                            next_url, allow_localhost=allow_localhost
                        )
                        next_origin = _origin_tuple(current_url)
                        if next_origin != current_origin:
                            # CR1-V026: Strip Authorization, Cookie, Proxy-Authorization & API keys across origins
                            req_headers = _strip_sensitive_headers(req_headers)
                            sess.cookies.clear()
                            sess.auth = None
                            current_origin = next_origin
                        continue

                    if resp.status_code != 200:
                        raise UnsafeRemoteURLError(f"Remote fetch failed with HTTP {resp.status_code} for {current_url}")

                    content_type = str(resp.headers.get("Content-Type") or "").split(";")[0].strip().lower()
                    if allowed_content_prefixes and content_type:
                        if not any(content_type.startswith(p) for p in allowed_content_prefixes):
                            raise UnsafeRemoteURLError(
                                f"Disallowed Content-Type '{content_type}' from {current_url}"
                            )

                    cl_hdr = resp.headers.get("Content-Length")
                    if cl_hdr:
                        try:
                            if int(cl_hdr) > max_bytes:
                                raise UnsafeRemoteURLError(
                                    f"Remote payload exceeds max limit ({cl_hdr} > {max_bytes} bytes)."
                                )
                        except ValueError:
                            pass

                    chunks = []
                    total = 0
                    for chunk in resp.iter_content(chunk_size=2048):
                        if cancellation_check and cancellation_check():
                            raise RemoteDownloadTimeoutError(f"Remote download cancelled while streaming {current_url}")
                        if time.monotonic() > deadline:
                            raise RemoteDownloadTimeoutError(
                                f"Remote download exceeded overall deadline ({total_budget:.2f}s) while streaming {current_url}"
                            )
                        if not chunk:
                            continue
                        total += len(chunk)
                        if total > max_bytes:
                            raise UnsafeRemoteURLError(
                                f"Remote stream exceeded max limit ({max_bytes} bytes) from {current_url}."
                            )
                        chunks.append(chunk)
                    return b"".join(chunks), content_type, current_url

    raise UnsafeRemoteURLError(f"Exceeded maximum redirect limit ({MAX_REDIRECT_HOPS}) for {url}")
