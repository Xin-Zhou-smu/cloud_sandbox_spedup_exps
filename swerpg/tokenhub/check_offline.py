"""Run as the solver before each CLI invocation. No third-party modules."""
import errno
import json
import os
from pathlib import Path
import socket
import ssl
import sys

# Some providers accept TCP locally before deciding whether to forward it.
# Receiving even an HTTP error or finishing a TLS handshake is not a pass.
BLOCKED = {errno.EACCES, errno.EPERM, errno.ECONNREFUSED, errno.ECONNRESET,
           errno.ENETUNREACH, errno.EHOSTUNREACH, errno.ETIMEDOUT, errno.EPIPE,
           errno.EAFNOSUPPORT}


def web(address, port):
    with socket.create_connection((address, port), timeout=3) as conn:
        if port == 443:
            # A certificate error should not hide an available connection.
            ctx = ssl.SSLContext(ssl.PROTOCOL_TLS_CLIENT)
            ctx.check_hostname = False
            ctx.verify_mode = ssl.CERT_NONE
            with ctx.wrap_socket(conn, server_hostname="one.one.one.one"):
                return "reachable"
        conn.sendall(b"HEAD / HTTP/1.0\r\nHost: one.one.one.one\r\n\r\n")
        return "reachable" if conn.recv(1) else "closed"


def direct_dns(kind):
    # A single standard A query for example.com to the public resolver.
    packet = bytes.fromhex("123401000001000000000000") + b"\x07example\x03com\x00\x00\x01\x00\x01"
    with socket.socket(socket.AF_INET, kind) as conn:
        conn.settimeout(3)
        conn.connect(("1.1.1.1", 53))
        if kind == socket.SOCK_STREAM:
            packet = len(packet).to_bytes(2, "big") + packet
        conn.sendall(packet)
        return "reachable" if conn.recv(512) else "closed"


def resolve():
    socket.getaddrinfo("example.com", 443)
    return "reachable"


def ipv6_unavailable():
    """E2B's isolated Docker network can return EADDRNOTAVAIL instead of ENETUNREACH."""
    if {name for _, name in socket.if_nameindex()} != {"lo"}:
        return False
    addresses = Path("/proc/net/if_inet6")
    if not addresses.exists():
        return not socket.has_ipv6
    return all(row.split()[0] == "0" * 31 + "1" and row.split()[-1] == "lo"
               for row in addresses.read_text().splitlines())


def check():
    with socket.create_connection(("127.0.0.1", 18431), timeout=2):
        pass
    probes = {"dns": resolve, "udp_dns": lambda: direct_dns(socket.SOCK_DGRAM),
              "tcp_dns": lambda: direct_dns(socket.SOCK_STREAM),
              "http_ipv4": lambda: web("1.1.1.1", 80),
              "https_ipv4": lambda: web("1.1.1.1", 443),
              "https_ipv6": lambda: web("2606:4700:4700::1111", 443)}
    results = {"loopback": "ok", "tcp_control": os.environ["SWERPG_TCP_GUARD"]}
    for name, probe in probes.items():
        try:
            results[name] = probe()
        except socket.gaierror as exc:
            if name == "https_ipv6" and exc.errno == socket.EAI_ADDRFAMILY and ipv6_unavailable():
                results[name] = "IPv6 unavailable"
                continue
            if name != "dns" or exc.errno not in (socket.EAI_NONAME, socket.EAI_AGAIN):
                raise
            results[name] = "no resolution"
        except (TimeoutError, ssl.SSLEOFError) as exc:
            results[name] = type(exc).__name__
        except OSError as exc:
            if name == "https_ipv6" and exc.errno == errno.EADDRNOTAVAIL and ipv6_unavailable():
                results[name] = "EADDRNOTAVAIL (loopback only)"
                continue
            if exc.errno not in BLOCKED:
                raise
            results[name] = errno.errorcode[exc.errno]
    return results


if __name__ == "__main__":
    outcome = check()
    print(json.dumps(outcome))
    sys.exit(int("reachable" in outcome.values() or outcome["udp_dns"] != "EACCES"))
