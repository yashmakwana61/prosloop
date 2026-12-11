"""Bounded, IP-pinned HTTPS access for LeadEngine discovery."""
import http.client
import ipaddress
import socket
import ssl
import time
from urllib.parse import urljoin, urlsplit
from urllib.robotparser import RobotFileParser

UA = 'ProsLoopLeadEngine/1.0'
TLS = ssl.create_default_context()


def public_address(value):
    ip = ipaddress.ip_address(value)
    return ip.is_global and not (ip.is_multicast or ip.is_reserved or
                                 (ip.version == 6 and (ip.ipv4_mapped or ip.sixtofour or ip.teredo)))


class PinnedHTTPS(http.client.HTTPSConnection):
    def __init__(self, host, address, timeout):
        super().__init__(host, timeout=timeout, context=TLS)
        self.address = address

    def connect(self):
        raw = socket.create_connection((self.address, 443), self.timeout)
        try:
            self.sock = self._context.wrap_socket(raw, server_hostname=self.host)
        except Exception:
            raw.close()
            raise


class PublicFetcher:
    def __init__(self, seconds=35, requests=36):
        import dns.resolver
        self.resolver = dns.resolver.Resolver()
        self.deadline = time.monotonic() + seconds
        self.remaining = requests
        self.robots = {}
        self.last = {}

    def _timeout(self):
        seconds = min(3.0, self.deadline - time.monotonic())
        if seconds <= 0:
            raise TimeoutError('Research time limit reached.')
        return seconds

    def _request(self, url, origin, parser=None):
        from dns.exception import DNSException
        for _ in range(3):
            parts = urlsplit(url)
            host = parts.hostname
            if (parts.scheme != 'https' or not host or parts.username is not None or
                    parts.port not in (None, 443) or len(url) > 2048 or parts.netloc != origin or (parser and not parser.can_fetch(UA, url))):
                return None
            if self.remaining <= 0:
                return None
            self.remaining -= 1
            addresses = []
            for family in ('A', 'AAAA'):
                try:
                    addresses += [str(item) for item in self.resolver.resolve(host, family, lifetime=self._timeout())]
                except DNSException:
                    continue
            if not addresses or not all(public_address(item) for item in addresses):
                return None
            delay = min(self._timeout(), max(0, self.last.get(host, 0) + .6 - time.monotonic()))
            if delay:
                time.sleep(delay)
            conn = PinnedHTTPS(host, addresses[0], self._timeout())
            self.last[host] = time.monotonic()
            try:
                target = parts.path or '/'
                if parts.query:
                    target += '?' + parts.query
                conn.request('GET', target, headers={'User-Agent': UA, 'Accept-Encoding': 'identity'})
                reply = conn.getresponse()
                if reply.status in (301, 302, 303, 307, 308) and reply.getheader('Location'):
                    url = urljoin(url, reply.getheader('Location'))
                    continue
                kind = (reply.getheader('Content-Type') or '').split(';')[0].strip().lower()
                if reply.status != 200:
                    return url, reply.status, kind, ''
                if kind not in ('text/html', 'application/xhtml+xml', 'text/plain') or reply.getheader('Content-Encoding', 'identity').lower() != 'identity':
                    return None
                body = bytearray()
                while len(body) <= 512_000:
                    self._timeout()
                    chunk = reply.read1(16384)
                    if not chunk:
                        return url, reply.status, kind, body.decode('utf-8', errors='replace')
                    body.extend(chunk)
                return None
            finally:
                conn.close()
        return None

    def get(self, url):
        try:
            parts = urlsplit(url)
            if parts.scheme != 'https' or not parts.hostname or parts.username is not None:
                return None
            origin = 'https://' + parts.netloc
            if origin not in self.robots:
                reply = self._request(origin + '/robots.txt', parts.netloc)
                parser = RobotFileParser()
                if reply and reply[1] in (200, 404, 410):
                    parser.parse(reply[3].splitlines())
                    self.robots[origin] = parser
                else:
                    self.robots[origin] = None
            parser = self.robots[origin]
            if parser is None or not parser.can_fetch(UA, url):
                return None
            reply = self._request(url, parts.netloc, parser)
            if reply and reply[1] == 200 and reply[2] in ('text/html', 'application/xhtml+xml'):
                if urlsplit(reply[0]).netloc == parts.netloc and parser.can_fetch(UA, reply[0]):
                    return reply[0], reply[3]
        except (OSError, ValueError, http.client.HTTPException):
            pass
        return None
