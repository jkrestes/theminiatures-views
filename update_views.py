#!/usr/bin/env python3
"""
update_views.py - builds views.json (the "Most viewed" order on theMINIATURES.eu)
from GoatCounter statistics and fx.json (daily EUR/CZK rate of the Czech National Bank)
and uploads both to the web server by FTP.

Runs every day on GitHub Actions (see .github/workflows/update-views.yml).
All private values come from GitHub repository secrets, never from this file:
  GC_TOKEN   GoatCounter API token with "Read statistics"
  FTP_HOST   e.g. ftp.theminiatures.eu
  FTP_USER   FTP user name
  FTP_PASS   FTP password
  FTP_DIR    folder for views.json, e.g. www (leave empty if FTP opens directly in www)
"""
import io, json, os, re, sys, time, ftplib, urllib.error, urllib.request
from datetime import datetime, timedelta, timezone

SITE     = os.environ.get("GC_SITE", "https://theminiatures.goatcounter.com").strip().rstrip("/")
TOKEN    = os.environ.get("GC_TOKEN", "").strip()
START    = os.environ.get("GC_START", "2026-01-01T00:00:00Z").strip()
FTP_HOST = re.sub(r"^ftps?://", "", os.environ.get("FTP_HOST", "").strip()).rstrip("/")
FTP_USER = os.environ.get("FTP_USER", "").strip()
FTP_PASS = os.environ.get("FTP_PASS", "")
FTP_DIR  = os.environ.get("FTP_DIR", "").strip().strip("/")
OUT      = "views.json"
MODEL_RE = re.compile(r"model/(.+)$")


def fail(msg):
    print("ERROR: " + msg)
    sys.exit(1)


class KeepAuthRedirect(urllib.request.HTTPRedirectHandler):
    """Python normally drops the Authorization header when a server redirects; keep it."""
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        new = super().redirect_request(req, fp, code, msg, headers, newurl)
        if new is not None and req.get_header("Authorization"):
            new.add_unredirected_header("Authorization", req.get_header("Authorization"))
        return new


OPENER = urllib.request.build_opener(KeepAuthRedirect)


def api(path):
    """GET a GoatCounter API path. Returns parsed JSON, or None for 400/404."""
    req = urllib.request.Request(SITE + path, headers={
        "Authorization": "Bearer " + TOKEN,
        "Content-Type": "application/json",
        "Accept": "application/json",
        "User-Agent": "Mozilla/5.0 (compatible; theminiatures-views/1.1)",
    })
    for attempt in range(5):
        try:
            with OPENER.open(req, timeout=60) as r:
                return json.load(r)
        except urllib.error.HTTPError as e:
            if e.code in (400, 404):
                return None
            if e.code in (401, 403):
                body = ""
                try:
                    body = e.read().decode("utf-8", "replace")[:300]
                except Exception:
                    pass
                print("GoatCounter answered HTTP %d for %s" % (e.code, e.geturl()))
                print("GoatCounter message: %s" % body)
                print("Token length received from the GC_TOKEN secret: %d characters (no spaces: %s)"
                      % (len(TOKEN), " " not in TOKEN))
                fail("GoatCounter token not accepted. Check the GC_TOKEN secret and its 'Read statistics' permission.")
            if e.code == 429 or e.code >= 500:
                time.sleep(5 * (attempt + 1))
                continue
            raise
        except urllib.error.URLError:
            time.sleep(5 * (attempt + 1))
    fail("GoatCounter did not answer: " + path)


def fetch_fx():
    """Daily EUR/CZK rate: Czech National Bank first, ECB (frankfurter.app) as backup."""
    try:
        req = urllib.request.Request("https://www.cnb.cz/en/financial-markets/foreign-exchange-market/central-bank-exchange-rate-fixing/central-bank-exchange-rate-fixing/daily.txt",
                                     headers={"User-Agent": "Mozilla/5.0 (compatible; theminiatures-fx/1.0)"})
        with urllib.request.urlopen(req, timeout=30) as r:
            lines = r.read().decode("utf-8", "replace").splitlines()
        date = lines[0].split("#")[0].strip() if lines else ""
        for ln in lines:
            parts = ln.split("|")
            if len(parts) == 5 and parts[3].strip() == "EUR":
                rate = float(parts[4].replace(",", ".")) / float(parts[2].replace(",", "."))
                if 15 < rate < 40:
                    return {"date": date, "source": "CNB", "eur_czk": round(rate, 4)}
    except Exception as e:
        print("CNB rate not available (%s), trying ECB..." % e)
    try:
        req = urllib.request.Request("https://api.frankfurter.app/latest?from=EUR&to=CZK",
                                     headers={"User-Agent": "Mozilla/5.0 (compatible; theminiatures-fx/1.0)"})
        with urllib.request.urlopen(req, timeout=30) as r:
            d = json.load(r)
        rate = float(d["rates"]["CZK"])
        if 15 < rate < 40:
            return {"date": d.get("date", ""), "source": "ECB", "eur_czk": round(rate, 4)}
    except Exception as e:
        print("ECB rate not available either (%s)." % e)
    return None


def upload(name, data):
    """Upload one file: encrypted FTPS first, then plain FTP (like most FTP programs)."""
    host, port = FTP_HOST, 21
    if ":" in host:
        host, port = host.rsplit(":", 1)
        port = int(port)
    errors = []
    for tls in (True, False):
        kind = "FTPS" if tls else "FTP"
        try:
            ftp = ftplib.FTP_TLS(timeout=60) if tls else ftplib.FTP(timeout=60)
            ftp.connect(host, port)
            ftp.login(FTP_USER, FTP_PASS)
            if tls:
                ftp.prot_p()
            ftp.set_pasv(True)
            if FTP_DIR:
                ftp.cwd(FTP_DIR)
            ftp.storbinary("STOR " + name, io.BytesIO(data))
            try:
                ftp.quit()
            except Exception:
                pass
            print("Uploaded %s (%s)." % (name, kind))
            return
        except Exception as e:
            errors.append("%s: %s" % (kind, e))
    fail("FTP upload of %s failed. %s" % (name, " | ".join(errors)))


def model_id(path):
    m = MODEL_RE.search(path or "")
    return urllib.request.unquote(m.group(1)) if m else None


def main():
    for name, val in (("GC_TOKEN", TOKEN), ("FTP_HOST", FTP_HOST), ("FTP_USER", FTP_USER), ("FTP_PASS", FTP_PASS)):
        if not val:
            fail("Secret %s is missing. Add it under Settings > Secrets and variables > Actions." % name)

    # exchange rate first, so it is updated even if the view statistics fail
    fx = fetch_fx()
    if fx:
        fx["updated"] = datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M UTC")
        print("EUR/CZK %s (%s %s)" % (fx["eur_czk"], fx["source"], fx["date"]))
        upload("fx.json", json.dumps(fx, separators=(",", ":")).encode("utf-8"))
    else:
        print("WARNING: no exchange rate available today, fx.json was not changed.")

    if api("/api/v0/me") is None:
        fail("Token check failed. Check GC_TOKEN.")
    print("GoatCounter token OK.")

    # 1) all tracked paths that belong to miniatures
    model_paths, total, samples = {}, 0, []
    for attempt in range(2):
        after = 0
        while True:
            r = api("/api/v0/paths?limit=200" + ("&after=%d" % after if after else ""))
            if not r:
                break
            for p in r.get("paths") or []:
                total += 1
                if len(samples) < 8:
                    samples.append(p.get("path"))
                mid = model_id(p.get("path"))
                if mid:
                    model_paths[str(p["id"])] = mid
                after = int(p["id"])
            time.sleep(0.3)
            if not r.get("more"):
                break
        if total:
            break
        time.sleep(20)
    print("Found %d tracked pages, %d of them are miniatures." % (total, len(model_paths)))
    if not model_paths:
        fail("No miniature views found, so views.json was NOT uploaded. Example pages: %s" % samples)

    # 2) view counts: batches of 50 (comma-separated), falling back to one path per request
    end = (datetime.now(timezone.utc) + timedelta(hours=1)).strftime("%Y-%m-%dT%H:00:00Z")
    base = "/api/v0/stats/hits?start=%s&end=%s" % (START, end)
    views = {}

    def add_hits(r):
        got = 0
        for h in (r or {}).get("hits") or []:
            got += 1
            mid = model_paths.get(str(h.get("path_id"))) or model_id(h.get("path"))
            n = int(h.get("count") or h.get("count_unique") or 0)
            if mid and n > 0:
                views[mid] = n
        return got

    ids = list(model_paths)
    single = False
    for i in range(0, len(ids), 50):
        batch = ids[i:i + 50]
        if not single:
            got = add_hits(api(base + "&limit=100&include_paths=" + ",".join(batch)))
            if len(batch) > 1 and got <= 1:
                single = True
                print("Reading views one page at a time...")
            time.sleep(0.3)
        if single:
            for b in batch:
                add_hits(api(base + "&limit=5&include_paths=" + b))
                time.sleep(0.3)

    data = json.dumps({"generated": datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M UTC"), "views": views},
                      separators=(",", ":")).encode("utf-8")
    with open(OUT, "wb") as f:
        f.write(data)
    print("Built %s with %d miniatures." % (OUT, len(views)))

    upload(OUT, data)


if __name__ == "__main__":
    main()
