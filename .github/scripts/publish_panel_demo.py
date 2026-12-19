"""Publish one fixed static FM demo on its own hoster.by subdomain."""
from hashlib import sha256
import io
from pathlib import Path
import secrets
import sys
import time
import ftplib
import fm_deploy_ftps as ftps

ORIGIN = "https://panel.floorstock.by"
ROOTS = ("/panel.floorstock.by/", "/www/panel.floorstock.by/")
NAME = "index.html"
SOURCE = Path(".github/panel-demo") / NAME
PREVIOUS_RELEASE = "d884b8cee65d5e43e97cc25acf7d65e5d10ac654a9f740facb977bd368a9c9c7"
RELEASE = "c3315fd33b5cc425f215c29920a9baaa37c9e94863006f7501914e4b6c1f429d"


def require(condition, reason):
    if not condition:
        raise ftps.DeployError(reason)


def read_remote(ftp, name, limit):
    out = io.BytesIO()

    def append(data):
        require(out.tell() + len(data) <= limit, "Unexpected file length")
        out.write(data)

    ftp.retrbinary("RETR " + name, append)
    return out.getvalue()


def publish():
    require(SOURCE.is_file() and not SOURCE.is_symlink(), "Missing demo")
    page = SOURCE.read_bytes()
    require(sha256(page).hexdigest() == RELEASE, "Unapproved build")
    initial = ftps.public_bytes(ORIGIN, "", 300000)
    if initial == page:
        print("Verified existing release at " + ORIGIN)
        return
    require(sha256(initial).hexdigest() == PREVIOUS_RELEASE, "A different site already exists")
    require(ftps.public_bytes(ORIGIN, NAME, len(initial)) == initial, "Index differs from previous release")
    with ftps.connect(ftps.trusted_ftps_context()) as ftp:
        for root in ROOTS:
            try:
                ftp.cwd(root)
            except ftplib.error_perm:
                continue
            require(ftp.pwd().rstrip("/") == root.rstrip("/"), "Unexpected FTPS folder")
            require(read_remote(ftp, NAME, len(initial)) == initial, "FTPS index differs from previous HTTPS release")
            break
        else:
            raise ftps.DeployError("No existing panel.floorstock.by folder available")
        # Prove the folder serves this origin with a fresh nonce before replacing its index.
        marker = "panel-check-" + secrets.token_hex(16) + ".txt"
        nonce = secrets.token_hex(32).encode("ascii")
        ftp.storbinary("STOR " + marker, io.BytesIO(nonce))
        try:
            require(ftps.public_bytes(ORIGIN, marker, len(nonce)) == nonce, "Panel folder proof failed")
        finally:
            ftp.delete(marker)
        print("Verified dedicated directory for panel.floorstock.by", flush=True)
        staged = ".panel-" + secrets.token_hex(16) + ".html"
        ftp.storbinary("STOR " + staged, io.BytesIO(page))
        try:
            require(read_remote(ftp, staged, len(page)) == page, "Incomplete transfer")
            require(read_remote(ftp, NAME, len(initial)) == initial, "Index changed while staging")
            ftp.rename(staged, NAME)
        except Exception:
            try:
                ftp.delete(staged)
            except ftplib.all_errors:
                pass
            raise
        require(read_remote(ftp, NAME, len(page)) == page, "Unexpected contents after rename")
        print("Published and verified index.html via FTPS", flush=True)
    for retry in range(3):
        try:
            if ftps.public_bytes(ORIGIN, "", len(page)) == page:
                print("HTTPS verification passed " + ORIGIN + "/ " + RELEASE, flush=True)
                return
        except OSError:
            pass
        time.sleep(2 ** retry)
    raise ftps.DeployError("Check HTTPS manually. Uploaded index has already been verified via FTPS.")


if __name__ == "__main__":
    try:
        publish()
    except ftps.DeployError as error:
        sys.exit("::error::" + str(error))
    except Exception as error:
        code = str(error)[:3]
        detail = " " + code if code.isdigit() else ""
        sys.exit("::error::" + type(error).__name__ + detail)
