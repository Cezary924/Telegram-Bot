import ipaddress
import select
import socket
import threading
import time
from socketserver import StreamRequestHandler, ThreadingTCPServer
from urllib.parse import urlsplit

schemes = ("http", "https")
connect_timeout = 10
idle_timeout = 60
longest_relay = 30 * 60
nat64 = ipaddress.ip_network("64:ff9b::/96")
head_limit = 64 * 1024
chunk_size = 64 * 1024
dropped_headers = ("connection", "proxy-connection", "proxy-authorization")


class Blocked(Exception):
    def __init__(self, key: str, **values) -> None:
        super().__init__(key)
        self.key, self.values = key, values


def is_public(address: str) -> bool:
    try:
        found = ipaddress.ip_address(address.split("%")[0])
    except ValueError:
        return False
    if isinstance(found, ipaddress.IPv6Address) and found.ipv4_mapped is not None:
        return is_public(str(found.ipv4_mapped))
    if found in nat64:
        return is_public(str(ipaddress.IPv4Address(int(found) & 0xffffffff)))
    is_local = isinstance(found, ipaddress.IPv6Address) and found.is_site_local
    return found.is_global and not found.is_multicast and not is_local


def is_neighbour(own: str, other: str) -> bool:
    here, there = (ipaddress.ip_address(address.split("%")[0]) for address in (own, other))
    return here.version == there.version == 6 and int(here) >> 64 == int(there) >> 64


def addresses_of(host: str, port: int) -> list[tuple]:
    try:
        found = socket.getaddrinfo(host, port, type=socket.SOCK_STREAM)
    except (OSError, UnicodeError) as error:
        raise Blocked("unreachable") from error
    if not found or not all(is_public(str(address[0])) for *_, address in found):
        raise Blocked("private")
    return found


def host_of(url: str) -> tuple[str, int]:
    parts = urlsplit(url)
    try:
        port = parts.port or (443 if parts.scheme == "https" else 80)
    except ValueError as error:
        raise Blocked("address") from error
    host = parts.hostname
    if parts.scheme not in schemes or not host or parts.username or parts.password:
        raise Blocked("address")
    return host, port


def check_address(url: str) -> None:
    addresses_of(*host_of(url))


def connect(host: str, port: int) -> socket.socket:
    for family, kind, protocol, _, address in addresses_of(host, port):
        try:
            link = socket.socket(family, kind, protocol)
        except OSError:
            continue
        link.settimeout(connect_timeout)
        try:
            link.connect(address)
            is_close = is_neighbour(str(link.getsockname()[0]), str(address[0]))
        except OSError:
            link.close()
            continue
        if is_close:
            link.close()
            raise Blocked("private")
        link.settimeout(idle_timeout)
        return link
    raise Blocked("unreachable")


def relay(client: socket.socket, site: socket.socket) -> None:
    others = {client: site, site: client}
    ends = time.monotonic() + longest_relay
    while time.monotonic() < ends:
        ready, _, _ = select.select([client, site], [], [], idle_timeout)
        if not ready:
            return
        for side in ready:
            data = side.recv(chunk_size)
            if not data:
                return
            others[side].sendall(data)


class Passage(StreamRequestHandler):
    rbufsize = 0
    timeout = idle_timeout

    def head(self) -> list[str]:
        lines, size = [], 0
        while size < head_limit:
            line = self.rfile.readline(head_limit)
            size += len(line)
            text = line.decode("latin-1").rstrip("\r\n")
            if not text:
                return lines
            lines.append(text)
        raise Blocked("address")

    @staticmethod
    def open(lines: list[str]) -> tuple[socket.socket, bytes]:
        if not lines:
            raise Blocked("address")
        method, target, version = lines[0].split(" ")
        if method == "CONNECT":
            return connect(*host_of("https://" + target)), b""
        site = connect(*host_of(target))
        parts = urlsplit(target)
        path = (parts.path or "/") + ("?" + parts.query if parts.query else "")
        kept = [line for line in lines[1:] if line.split(":")[0].strip().lower() not in dropped_headers]
        return site, "\r\n".join([" ".join((method, path, version)), *kept, "Connection: close", "", ""]
                                 ).encode("latin-1")

    def answer(self, status: str) -> None:
        self.wfile.write(("HTTP/1.1 " + status + "\r\n").encode("latin-1"))

    def handle(self) -> None:
        try:
            site, request = self.open(self.head())
        except (Blocked, ValueError) as error:
            is_away = isinstance(error, Blocked) and error.key == "unreachable"
            self.answer(("502 Bad Gateway" if is_away else "403 Forbidden")
                        + "\r\nContent-Length: 0\r\nConnection: close\r\n")
            return
        with site:
            if request:
                site.sendall(request)
            else:
                self.answer("200 Connection established\r\n")
            relay(self.connection, site)


class Gate(ThreadingTCPServer):
    daemon_threads = True

    def handle_error(self, request, client_address) -> None:
        return


gates: list[Gate] = []
gates_lock = threading.Lock()


def proxy_address() -> str:
    with gates_lock:
        if not gates:
            opened = Gate(("127.0.0.1", 0), Passage)
            threading.Thread(target=opened.serve_forever, daemon=True, name="gate").start()
            gates.append(opened)
        return "http://127.0.0.1:" + str(gates[0].server_address[1])


def proxies() -> dict[str, str]:
    return {scheme: proxy_address() for scheme in schemes}
