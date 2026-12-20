"""Publish the two approved FM demo files in the proven panel directory."""
import ftplib
from hashlib import sha256
import http.client
import io
import json
from pathlib import Path, PurePosixPath
import secrets
import sys
import time

import fm_deploy_ftps as ftps

HOST = "panel.floorstock.by"
ORIGIN = "https://" + HOST
FM_ORIGIN = "https://fm.floorstock.by"
ROOTS = ("/panel.floorstock.by/", "/www/panel.floorstock.by/")
INDEX = "index.html"
API = "fm-exchange-v1.php"
SOURCE = Path(".github/panel-demo")
PREVIOUS_RELEASE = "c3315fd33b5cc425f215c29920a9baaa37c9e94863006f7501914e4b6c1f429d"
RELEASE = {
    INDEX: "d95d6ad4061ded21f4dea289b9aa65625b158ebf8cc8188a5146bcadfa05c44f",
    API: "620535e04038433753bc52f4e6698447244cbf944755e8477bef2bbf8e8c32f3",
}


def require(condition, reason):
    if not condition:
        raise ftps.DeployError(reason)


def approved_file(name):
    path = SOURCE / name
    require(path.is_file() and not path.is_symlink(), "Missing release file " + name)
    data = path.read_bytes()
    require(sha256(data).hexdigest() == RELEASE[name], "Unapproved build of " + name)
    return data


def read_remote(ftp, name, limit):
    out = io.BytesIO()

    def append(data):
        require(out.tell() + len(data) <= limit, "Unexpected file length for " + name)
        out.write(data)

    ftp.retrbinary("RETR " + name, append)
    return out.getvalue()


def api_present(ftp, api):
    # A failed RETR alone cannot prove absence (it may mean permission denied).
    names = {PurePosixPath(entry).name for entry in ftp.nlst()}
    require(INDEX in names, "Cannot verify the panel folder listing")
    require(not any(n != API and n.lower() == API for n in names), "Conflicting API filename")
    if API not in names:
        return False
    require(read_remote(ftp, API, len(api)) == api, "A different API file already exists")
    return True


def verify_api():
    # Use a fresh, cookieless client. No redirects, customer data or order creation.
    for method in ("OPTIONS", "POST"):
        headers = {"Origin": FM_ORIGIN, "Cache-Control": "no-cache"}
        body = None
        if method == "OPTIONS":
            headers.update({"Access-Control-Request-Method": "POST",
                            "Access-Control-Request-Headers": "content-type"})
        else:
            headers["Content-Type"] = "application/json"
            body = b'{"action":"list"}'
        client = http.client.HTTPSConnection(HOST, timeout=15)
        try:
            client.request(method, "/" + API, body, headers)
            response = client.getresponse()
            require(response.status == (204 if method == "OPTIONS" else 200),
                    "API " + method + " returned HTTP " + str(response.status))
            require(response.getheader("Access-Control-Allow-Origin") == FM_ORIGIN
                    and response.getheader("Access-Control-Allow-Credentials") == "true",
                    "API origin or credentials check failed")
            if method == "OPTIONS":
                require(response.getheader("Access-Control-Allow-Methods") == "POST"
                        and response.getheader("Access-Control-Allow-Headers", "").lower() == "content-type",
                        "API preflight failed")
                continue
            require(response.headers.get_content_type() == "application/json",
                    "API did not return JSON")
            result = json.loads(response.read(4096))
            require(isinstance(result, dict) and result.get("ok") is True
                    and result.get("orders") == [] and result.get("oneCEnabled") is False,
                    "Expected a new empty demo session with 1C disabled")
        finally:
            client.close()
    print("Verified HTTPS API, CORS and disabled 1C", flush=True)


def install(ftp, name, data, initial, api):
    staged = ".panel-" + secrets.token_hex(16) + PurePosixPath(name).suffix
    try:
        ftp.storbinary("STOR " + staged, io.BytesIO(data))
        require(read_remote(ftp, staged, len(data)) == data, "Incomplete transfer of " + name)
        require(read_remote(ftp, INDEX, len(initial)) == initial, "Index changed while staging")
        require(api_present(ftp, api) == (name == INDEX), "API changed while staging")
        ftp.rename(staged, name)
    except Exception:
        try:
            ftp.delete(staged)
        except ftplib.all_errors:
            pass
        raise
    require(read_remote(ftp, name, len(data)) == data, "Unexpected contents after rename of " + name)
    print("Published and verified " + name + " via FTPS", flush=True)


def publish():
    page, api = approved_file(INDEX), approved_file(API)
    initial = ftps.public_bytes(ORIGIN, "", max(300000, len(page)))
    require(initial == page or sha256(initial).hexdigest() == PREVIOUS_RELEASE,
            "A different site already exists")
    require(ftps.public_bytes(ORIGIN, INDEX, len(initial)) == initial, "Index differs from homepage")
    with ftps.connect(ftps.trusted_ftps_context()) as ftp:
        for root in ROOTS:
            try:
                ftp.cwd(root)
            except ftplib.error_perm:
                continue
            require(ftp.pwd().rstrip("/") == root.rstrip("/"), "Unexpected FTPS folder")
            require(read_remote(ftp, INDEX, len(initial)) == initial, "FTPS index differs from HTTPS")
            break
        else:
            raise ftps.DeployError("No existing panel.floorstock.by folder available")

        has_api = api_present(ftp, api)
        # Prove the folder serves this origin with a fresh nonce before any installation.
        marker = "panel-check-" + secrets.token_hex(16) + ".txt"
        nonce = secrets.token_hex(32).encode("ascii")
        ftp.storbinary("STOR " + marker, io.BytesIO(nonce))
        try:
            require(ftps.public_bytes(ORIGIN, marker, len(nonce)) == nonce, "Panel folder proof failed")
        finally:
            ftp.delete(marker)
        print("Verified dedicated directory for panel.floorstock.by", flush=True)

        if not has_api:
            install(ftp, API, api, initial, api)
        # Stop here on host PHP or CORS errors. A retry can reuse the verified API.
        verify_api()
        if initial != page:
            install(ftp, INDEX, page, initial, api)
    for retry in range(3):
        try:
            if all(ftps.public_bytes(ORIGIN, name, len(page)) == page for name in ("", INDEX)):
                break
        except OSError:
            pass
        time.sleep(2 ** retry)
    else:
        raise ftps.DeployError("HTTPS verification of the panel homepage failed")
    verify_api()
    print("HTTPS verification passed " + ORIGIN + "/ " + RELEASE[INDEX], flush=True)


if __name__ == "__main__":
    try:
        publish()
    except ftps.DeployError as error:
        sys.exit("::error::" + str(error))
    except Exception as error:
        code = str(error)[:3]
        detail = " " + code if code.isdigit() else ""
        sys.exit("::error::" + type(error).__name__ + detail)
