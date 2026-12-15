"""Download external inputs to a new file, leaving any existing data alone."""

import hashlib
import os
from pathlib import Path
from tempfile import NamedTemporaryFile
from urllib.parse import urlsplit
from urllib.request import HTTPRedirectHandler, build_opener


def _require_https(url: str) -> None:
    parts = urlsplit(url)
    if parts.scheme != "https" or not parts.hostname or parts.username is not None:
        raise ValueError("Use an HTTPS URL without embedded credentials.")


class _SecureRedirect(HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        _require_https(newurl)
        return super().redirect_request(req, fp, code, msg, headers, newurl)


def download(url: str, target: Path, *, limit: int, sha256: str | None = None) -> None:
    _require_https(url)
    digest = hashlib.sha256()
    size = 0
    target.parent.mkdir(parents=True, exist_ok=True)
    with NamedTemporaryFile(dir=target.parent) as tmp:
        with build_opener(_SecureRedirect).open(url, timeout=90) as response:
            while chunk := response.read(1024**2):
                size += len(chunk)
                if size > limit:
                    raise ValueError(f"{target.name} exceeds the {limit} byte limit")
                digest.update(chunk)
                tmp.write(chunk)
        if sha256 is not None and digest.hexdigest() != sha256:
            raise ValueError(f"SHA-256 mismatch for {target.name}. Download discarded.")
        tmp.flush()
        # Same filesystem. A concurrent install cannot replace an existing file.
        os.link(tmp.name, target)
