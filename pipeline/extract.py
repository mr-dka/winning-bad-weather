import hashlib
import shutil
import sys
import urllib.error
import urllib.request

USER_AGENT = "mba667b-nyc-rideshare-warehouse/1.0"


class NotPublished(Exception):
    pass


def head(url):
    """Return (etag, content_length) for a remote file, or raise NotPublished."""
    req = urllib.request.Request(url, method="HEAD", headers={"User-Agent": USER_AGENT})
    try:
        with urllib.request.urlopen(req, timeout=60) as resp:
            etag = (resp.headers.get("ETag") or "").strip('"') or None
            length = resp.headers.get("Content-Length")
            return etag, int(length) if length else None
    except urllib.error.HTTPError as e:
        # CloudFront/S3 answers 403 for objects that do not exist yet.
        if e.code in (403, 404):
            raise NotPublished(f"{url} -> HTTP {e.code}") from e
        raise


def download(url, dest):
    dest.parent.mkdir(parents=True, exist_ok=True)
    part = dest.with_suffix(dest.suffix + ".part")
    req = urllib.request.Request(url, headers={"User-Agent": USER_AGENT})
    with urllib.request.urlopen(req, timeout=300) as resp, open(part, "wb") as out:
        total = int(resp.headers.get("Content-Length") or 0)
        done = 0
        while True:
            chunk = resp.read(1 << 20)
            if not chunk:
                break
            out.write(chunk)
            done += len(chunk)
            if total:
                sys.stdout.write(f"\r  {dest.name}: {done / 1e6:,.0f} / {total / 1e6:,.0f} MB")
                sys.stdout.flush()
    if total:
        sys.stdout.write("\n")
    shutil.move(str(part), str(dest))


def sha256(path):
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for chunk in iter(lambda: f.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()
