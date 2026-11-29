import socket
import threading
from collections.abc import Iterator
from socketserver import StreamRequestHandler, ThreadingTCPServer

import pytest
import requests

from core import web

public = "93.184.216.34"


@pytest.mark.parametrize("address, is_open", [
    ("127.0.0.1", False), ("10.1.2.3", False), ("172.16.0.1", False), ("192.168.0.2", False),
    ("169.254.169.254", False), ("100.64.0.1", False), ("0.0.0.0", False), ("224.0.0.1", False), ("::1", False),
    ("fe80::1%en0", False), ("fd00::1", False), ("::ffff:127.0.0.1", False), ("::ffff:192.168.0.2", False),
    ("not an address", False), ("", False), (public, True), ("2606:4700::1111", True)])
def test_only_public_addresses_count_as_public(address, is_open):
    assert web.is_public(address) is is_open


# noinspection HttpUrlsUsage
@pytest.mark.parametrize("url", ["ftp://example.com/file", "https://user:secret@example.com/", "https:///nothing",
                                 "http://example.com:99999/"])
def test_only_plain_web_addresses_are_opened(url):
    with pytest.raises(web.Blocked) as caught:
        web.check_address(url)
    assert caught.value.key == "address"


@pytest.fixture
def hosts(monkeypatch) -> dict[str, list[str]]:
    named: dict[str, list[str]] = {}
    known = socket.getaddrinfo

    def resolve(host, port, *arguments, **options):
        if host in named:
            if not named[host]:
                raise OSError("no such host")
            return [(socket.AF_INET, socket.SOCK_STREAM, 6, "", (address, port)) for address in named[host]]
        return known(host, port, *arguments, **options)

    monkeypatch.setattr(web.socket, "getaddrinfo", resolve)
    return named


class Site(StreamRequestHandler):
    asked: list[tuple[str, str]] = []

    def handle(self) -> None:
        path = self.rfile.readline().decode().split()[1]
        head = {}
        for line in iter(self.rfile.readline, b"\r\n"):
            name, value = line.decode().strip().split(": ", 1)
            head[name.lower()] = value
        body = self.rfile.read(int(head.get('content-length', 0))).decode()
        self.asked.append((path, body or head.get('connection', "")))
        self.wfile.write(b"HTTP/1.1 200 OK\r\nContent-Length: 5\r\n\r\nhello")


@pytest.fixture
def port(monkeypatch) -> Iterator[int]:
    monkeypatch.setattr(Site, "asked", [])
    with ThreadingTCPServer(("127.0.0.1", 0), Site) as server:
        threading.Thread(target=server.serve_forever, daemon=True).start()
        yield int(server.server_address[1])
        server.shutdown()


@pytest.fixture
def proxy() -> tuple[str, int]:
    return "127.0.0.1", int(web.proxy_address().rsplit(":", 1)[1])


def ask(url: str, method: str = "GET", **options) -> requests.Response:
    with requests.Session() as session:
        session.trust_env = False
        session.proxies = web.proxies()
        return session.request(method, url, timeout=5, **options)


# noinspection HttpUrlsUsage
def address_of(port: int, host: str, path: str = "/") -> str:
    return "http://" + host + ":" + str(port) + path


@pytest.mark.parametrize("addresses", [["127.0.0.1"], [public, "127.0.0.1"]])
def test_a_name_that_leads_home_is_refused(hosts, addresses):
    hosts['evil.example'] = addresses
    with pytest.raises(web.Blocked) as caught:
        web.check_address("https://evil.example/")
    assert caught.value.key == "private"


def test_an_unknown_name_is_unreachable(hosts):
    hosts['gone.example'] = []
    with pytest.raises(web.Blocked) as caught:
        web.check_address("https://gone.example/")
    assert caught.value.key == "unreachable"


def test_the_gate_does_not_lead_to_the_local_network(hosts, port):
    hosts['evil.example'] = ["127.0.0.1"]
    for host in ("127.0.0.1", "localhost", "evil.example"):
        assert ask(address_of(port, host)).status_code == 403
        with pytest.raises(requests.exceptions.ProxyError):
            ask(address_of(port, host).replace("http", "https"))
    assert Site.asked == []


def test_a_name_that_changes_its_address_after_the_check_is_refused(hosts, port):
    hosts['evil.example'] = [public]
    web.check_address(address_of(port, "evil.example"))
    hosts['evil.example'] = ["127.0.0.1"]
    assert ask(address_of(port, "evil.example")).status_code == 403
    assert Site.asked == []


def test_the_gate_passes_a_public_page(hosts, port, monkeypatch):
    monkeypatch.setattr(web, "is_public", lambda _address: True)
    hosts['good.example'] = ["127.0.0.1"]
    got = ask(address_of(port, "good.example", "/a?b=c"))
    assert (got.status_code, got.text) == (200, "hello")
    assert Site.asked == [("/a?b=c", "close")]


def test_the_gate_passes_what_is_sent(hosts, port, monkeypatch):
    monkeypatch.setattr(web, "is_public", lambda _address: True)
    assert ask(address_of(port, "127.0.0.1", "/form"), "POST", data="text1").text == "hello"
    assert Site.asked == [("/form", "text1")]


def test_the_gate_opens_a_tunnel(port, proxy, monkeypatch):
    monkeypatch.setattr(web, "is_public", lambda _address: True)
    with socket.create_connection(proxy, timeout=5) as link:
        link.sendall(b"CONNECT 127.0.0.1:" + str(port).encode() + b" HTTP/1.1\r\n\r\n")
        assert link.recv(100) == b"HTTP/1.1 200 Connection established\r\n\r\n"
        link.sendall(b"GET /inside HTTP/1.0\r\n\r\n")
        assert b"200 OK" in link.recv(1000)
    assert Site.asked[0][0] == "/inside"


@pytest.mark.parametrize("sent, status", [
    (b"\r\n", b"403"), (b"nonsense\r\n\r\n", b"403"), (b"GET /path HTTP/1.1\r\n\r\n", b"403"),
    (b"GET ftp://example.com/ HTTP/1.1\r\n\r\n", b"403"), (b"CONNECT gone.example:443 HTTP/1.1\r\n\r\n", b"502")])
def test_an_odd_request_is_refused(hosts, proxy, sent, status):
    hosts['gone.example'] = []
    with socket.create_connection(proxy, timeout=5) as link:
        link.sendall(sent)
        assert link.recv(100).startswith(b"HTTP/1.1 " + status)


def test_there_is_one_gate():
    assert web.proxy_address() == web.proxy_address()
