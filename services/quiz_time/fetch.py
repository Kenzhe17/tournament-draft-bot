"""SSRF-safe streaming downloader for manual .siq imports.

Только ручной запуск владельцем через /quiz import url:. Никакого
автоматического скачивания по расписанию.

Защиты:
- схема только http/https, без credentials в URL;
- DNS-резолв и отказ на private/loopback/link-local/reserved IP
  (каждый hop редиректа проверяется заново — защита от redirect-based
  SSRF и open-redirect на внутренние адреса);
- лимит редиректов, лимит размера, проверка свободного места на диске;
- Google Drive public links конвертируются в прямой download-URL.

DNS-rebinding закрыт: ``_PinnedPublicResolver`` — кастомный resolver
для aiohttp, который на этапе CONNECT заново резолвит имя и отбрасывает
private/loopback/link-local/reserved адреса; подключение идёт только к
уже проверенным публичным IP, повторного «непроверенного» резолва нет.
Результат пинится на время сессии.
"""

from __future__ import annotations

import ipaddress
import os
import re
import shutil
import socket
from collections.abc import Awaitable, Callable
from pathlib import Path
from urllib.parse import urljoin, urlparse

import aiohttp

MAX_DOWNLOAD_BYTES = int(
    os.getenv("QUIZ_SIQ_MAX_DOWNLOAD_BYTES", str(500 * 1024 * 1024)))
MAX_REDIRECTS = 5
_CHUNK = 256 * 1024
_DISK_RECHECK_EVERY = 64 * 1024 * 1024
_UA = "quiz-time-bot/1.0 (+manual siq import)"
_TIMEOUT = aiohttp.ClientTimeout(total=600, connect=30, sock_read=60)

ProgressCb = Callable[[int, int | None], Awaitable[None]]


class FetchError(Exception):
    """Ошибка скачивания (пользовательский/валидационный отказ)."""


def _bad_ip(ip: ipaddress.IPv4Address | ipaddress.IPv6Address) -> bool:
    return (ip.is_private or ip.is_loopback or ip.is_link_local
            or ip.is_multicast or ip.is_reserved or ip.is_unspecified)


class _PinnedPublicResolver(aiohttp.resolver.ThreadedResolver):
    """DNS-резолвер с фильтром приватных IP на этапе connect.

    ``_check_url`` проверяет адреса на этапе валидации URL, но между
    проверкой и подключением возможен DNS rebinding (TTL=0). Этот
    resolver — вторая линия: aiohttp получает от него только
    публичные адреса, и коннект идёт именно к ним (SNI/Host остаются
    от исходного URL — TLS не ломается). Результат пинится на время
    сессии, чтобы последующие redirect-hop'ы не перерезолвивали имя.
    """

    def __init__(self) -> None:
        super().__init__()
        self._pin: dict[tuple[str, int, int], list] = {}

    async def resolve(self, host: str, port: int = 0,
                      family: socket.AddressFamily = socket.AF_INET
                      ) -> list:
        key = (host, int(port or 0), int(family or 0))
        if key in self._pin:
            return list(self._pin[key])
        results = await super().resolve(host, port, family)
        good = []
        for r in results:
            # ResolveResult — TypedDict (aiohttp>=3.12): доступ по ключу.
            raw_host = r.get("host") if isinstance(r, dict) else r.host
            try:
                ip = ipaddress.ip_address(
                    str(raw_host).split("%")[0].strip("[]"))
            except (ValueError, TypeError):
                continue
            if not _bad_ip(ip):
                good.append(r)
        if not good:
            # Все адреса приватные/невалидные — refuse как у _check_url.
            raise FetchError("private_address")
        self._pin[key] = good
        return list(good)


def _check_url(url: str) -> str:
    """Валидация схемы/host + DNS: все адреса должны быть публичными."""
    try:
        p = urlparse(url)
    except Exception as e:
        raise FetchError("bad_url") from e
    if p.scheme not in ("http", "https"):
        raise FetchError("bad_scheme")
    if not p.hostname:
        raise FetchError("bad_host")
    if p.username or p.password:
        raise FetchError("credentials_in_url")
    host = p.hostname
    # IP-литерал проверяем напрямую, имя — через DNS.
    try:
        infos = socket.getaddrinfo(host, p.port or (443 if p.scheme == "https" else 80),
                                   type=socket.SOCK_STREAM)
    except socket.gaierror as e:
        raise FetchError("dns_failed") from e
    addrs = {ai[4][0] for ai in infos}
    if not addrs:
        raise FetchError("dns_failed")
    for a in addrs:
        try:
            ip = ipaddress.ip_address(a.split("%")[0])
        except ValueError:
            raise FetchError("bad_host")
        if _bad_ip(ip):
            raise FetchError("private_address")
    return url


_DRIVE_PATTERNS = (
    re.compile(r"drive\.google\.com/file/d/([A-Za-z0-9_-]{10,})"),
    re.compile(r"drive\.google\.com/(?:uc|open)\?[^#]*\bid=([A-Za-z0-9_-]{10,})"),
    re.compile(r"drive\.usercontent\.google\.com/download\?[^#]*\bid=([A-Za-z0-9_-]{10,})"),
    re.compile(r"docs\.google\.com/[^?#]*/d/([A-Za-z0-9_-]{10,})"),
)


def normalize_url(url: str) -> str:
    """Google Drive public link -> прямой download endpoint."""
    url = url.strip()
    for pat in _DRIVE_PATTERNS:
        m = pat.search(url)
        if m:
            fid = m.group(1)
            return ("https://drive.usercontent.google.com/download"
                    f"?id={fid}&export=download&confirm=t")
    return url


async def _read_response(
    session: aiohttp.ClientSession, url: str, dest: Path,
    progress: ProgressCb | None,
) -> int:
    """GET с ручными редиректами; каждый hop проходит _check_url."""
    current = _check_url(url)
    redirects = 0
    while True:
        async with session.get(current, allow_redirects=False,
                               headers={"User-Agent": _UA}) as resp:
            if resp.status in (301, 302, 303, 307, 308):
                redirects += 1
                if redirects > MAX_REDIRECTS:
                    raise FetchError("too_many_redirects")
                loc = resp.headers.get("Location")
                if not loc:
                    raise FetchError("bad_redirect")
                current = _check_url(urljoin(current, loc))
                continue
            if resp.status != 200:
                raise FetchError(f"http_{resp.status}")
            total = resp.content_length
            if total is not None and total > MAX_DOWNLOAD_BYTES:
                raise FetchError("too_large")
            # Свободное место: требуем total (или лимит) + запас.
            need = min(total or MAX_DOWNLOAD_BYTES, MAX_DOWNLOAD_BYTES)
            free = shutil.disk_usage(dest.parent).free
            if free < need + 64 * 1024 * 1024:
                raise FetchError("disk_space")
            written = 0
            since_check = 0
            with dest.open("wb") as f:
                async for chunk in resp.content.iter_chunked(_CHUNK):
                    written += len(chunk)
                    if written > MAX_DOWNLOAD_BYTES:
                        raise FetchError("too_large")
                    f.write(chunk)
                    since_check += len(chunk)
                    if since_check >= _DISK_RECHECK_EVERY:
                        since_check = 0
                        if shutil.disk_usage(dest.parent).free < _DISK_RECHECK_EVERY:
                            raise FetchError("disk_space")
                    if progress is not None:
                        await progress(written, total)
            return written


async def download_to_file(
    url: str, dest: Path, *, progress: ProgressCb | None = None,
) -> int:
    """Скачать url в dest потоково. Возвращает число байт."""
    dest = Path(dest)
    dest.parent.mkdir(parents=True, exist_ok=True)
    final_url = normalize_url(url)
    conn = aiohttp.TCPConnector(
        limit=4, ttl_dns_cache=300,
        resolver=_PinnedPublicResolver())
    async with aiohttp.ClientSession(connector=conn,
                                     timeout=_TIMEOUT) as session:
        try:
            return await _read_response(session, final_url, dest, progress)
        except FetchError:
            raise
        except TimeoutError as e:
            raise FetchError("timeout") from e
        except aiohttp.ClientError as e:
            raise FetchError(f"network:{type(e).__name__}") from e
        except OSError as e:
            raise FetchError(f"io:{e}") from e
