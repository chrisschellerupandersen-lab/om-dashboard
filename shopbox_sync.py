"""
Shopbox-salgssync via det officielle REST API (ingen CSV/xlsx, ingen browser).

Henter kassebonner (/baskets) direkte fra Shopbox og sender salgslinjerne til
dashboardet. Fordi det er rene HTTP-kald, kan det køre automatisk på Railway.

Docs: https://docs.shopbox.com/  ·  Base: https://api-dev.shopbox.com/api/v3
Auth: accessToken som query-param + client (butiks-id, heltal).

────────────────────────────────────────────────────────────────────────────
OPSÆTNING (miljøvariabler — token må ALDRIG stå i koden/git):
    setx SHOPBOX_TOKEN   "din-api-token"
    setx SHOPBOX_CLIENT  "dit-butiks-id"      (heltal)
    setx SHOPBOX_BASE    "https://api-dev.shopbox.com/api/v3"  (valgfri; default = produktion)

BRUG:
    py shopbox_sync.py --inspect          # 1) vis dataformat (kør denne FØRST)
    py shopbox_sync.py                     # i går + i dag → upload
    py shopbox_sync.py --dato 2026-07-22
    py shopbox_sync.py --dage 7
    py shopbox_sync.py --dato 2026-07-22 --dry   # map uden at uploade
────────────────────────────────────────────────────────────────────────────
"""
import os
import re
import sys
import json
from datetime import date, datetime, timedelta

import requests

RAILWAY_URL    = os.environ.get("RAILWAY_URL", "https://om-dashboard-production-0f3a.up.railway.app")
# Ingen hardcodet standardværdi. Sæt WEBHOOK_SECRET lokalt til samme værdi som i Railway.
WEBHOOK_SECRET = os.environ.get("WEBHOOK_SECRET", "")

BASE    = os.environ.get("SHOPBOX_BASE", "https://api.shopbox.com/api/v3").rstrip("/")
TOKEN   = os.environ.get("SHOPBOX_TOKEN", "")
CLIENT  = os.environ.get("SHOPBOX_CLIENT", "")
# Alternativ til en fast token: log ind mod den valgte server (BASE) og få en
# frisk accessToken hver gang — så er den ALTID for det rigtige miljø.
USER    = os.environ.get("SHOPBOX_USER", "")
PASS    = os.environ.get("SHOPBOX_PASS", "")
# Beløb i basket-linjer er heltal (typisk øre). Divideres med denne. Bekræft med --inspect.
BELOEB_DIVISOR = float(os.environ.get("SHOPBOX_AMOUNT_DIVISOR", "100"))


def _tjek_konfig():
    if not CLIENT:
        sys.exit("FEJL: sæt SHOPBOX_CLIENT (butiks-id) først.")
    if not TOKEN and not (USER and PASS):
        sys.exit("FEJL: sæt enten SHOPBOX_TOKEN, eller SHOPBOX_USER + SHOPBOX_PASS.")


def config_status() -> dict:
    """Diagnose uden at lække værdier: hvilke variabler er sat?"""
    return {
        "base": BASE,
        "har_fast_token": bool(os.environ.get("SHOPBOX_TOKEN", "").strip()),
        "har_login": bool(USER and PASS),
        "har_client": bool(CLIENT),
        "bruger": "fast token" if os.environ.get("SHOPBOX_TOKEN", "").strip()
                  else ("login" if (USER and PASS) else "INTET"),
    }


def _access_token() -> str:
    """Fast token hvis sat, ellers log ind mod BASE og få en frisk token.
    Login mod produktions-BASE giver automatisk en produktions-token."""
    global TOKEN
    if TOKEN:
        return TOKEN
    r = requests.post(f"{BASE}/authenticate/credentials",
                      json={"username": USER.strip(), "password": PASS}, timeout=60)
    if r.status_code not in (200, 201):
        # Svaret er Shopbox' egen fejl (indeholder ikke vores kodeord) — vis det,
        # så vi kan se hvad der er galt.
        sys.exit(f"FEJL: login HTTP {r.status_code} mod {BASE}. Shopbox svar: {r.text[:250]}")
    try:
        TOKEN = r.json().get("accessToken", "")
    except Exception:
        TOKEN = ""
    if not TOKEN:
        sys.exit("FEJL: intet accessToken i login-svaret.")
    return TOKEN


def _saniter(s: str) -> str:
    return re.sub(r"accessToken=[^&\s\"']+", "accessToken=***", str(s))


def api_get(path: str, **params) -> dict:
    params.setdefault("accessToken", _access_token())
    params.setdefault("client", CLIENT)
    # Token lægges i URL'en af API'et — sørg for at den ALDRIG havner i en
    # fejlbesked/traceback (ellers lækkes den). Derfor egne, sanerede fejl.
    r = requests.get(f"{BASE}{path}", params=params, timeout=60)
    if r.status_code == 401:
        sys.exit("FEJL: 401 — token afvist (ugyldig token eller forkert miljø).")
    if not r.ok:
        sys.exit(f"FEJL: HTTP {r.status_code} på '{path}'. Svar: {_saniter(r.text[:250])}")
    try:
        return r.json()
    except Exception:
        sys.exit(f"FEJL: uventet svar fra '{path}' (ikke JSON).")


# ── Hjælpere til at gætte struktur robust ─────────────────────────────────────

def _dato_af_basket(b: dict) -> str | None:
    for k in ("crdate", "tstamp", "created", "date", "timestamp"):
        v = b.get(k)
        if isinstance(v, (int, float)) and v > 1_000_000_000:
            return datetime.fromtimestamp(v).strftime("%Y-%m-%d")
    for k in ("crdate_formatted", "date_formatted", "created_at"):
        v = b.get(k)
        if isinstance(v, str) and len(v) >= 10:
            return v[:10]
    return None


def _tid_af_basket(b: dict) -> int:
    for k in ("crdate", "tstamp", "created", "timestamp"):
        v = b.get(k)
        if isinstance(v, (int, float)) and v > 1_000_000_000:
            return datetime.fromtimestamp(v).hour
    return -1


def _linjer_i_basket(b: dict) -> list:
    for k in ("sales", "products", "items", "basketProducts", "lines", "basket_products"):
        v = b.get(k)
        if isinstance(v, list):
            return v
    return []


def _f(v, div=1.0):
    try:
        return round(float(v) / div, 2)
    except (ValueError, TypeError):
        return 0.0


# ── Inspektion: vis det rigtige dataformat ────────────────────────────────────

def api_try(path: str, **params) -> dict:
    """Rå GET uden at afbryde ved fejl — til diagnose."""
    params.setdefault("accessToken", _access_token())
    if "client" not in params:
        params["client"] = CLIENT
    try:
        r = requests.get(f"{BASE}{path}", params=params, timeout=40)
        return {"status": r.status_code, "svar": _saniter(r.text[:120])}
    except Exception as e:
        return {"status": "fejl", "svar": str(e)[:80]}


def probe_endpoints() -> dict:
    """Test flere endpoints så vi kan se om fejlen er /baskets-specifik
    eller hele kontoen (forkert client-id)."""
    _tjek_konfig()
    out = {"base": BASE, "client": CLIENT}
    for p in ("/branches", "/cash-registers", "/staff", "/products", "/baskets"):
        out[p] = api_try(p)
    out["/baskets uden client"] = api_try("/baskets", client=None)
    return out


def inspect_data() -> dict:
    """Returnér dataformatet som dict (bruges af CLI og af Railway-endpointet).
    Ingen token/kunde-data lækkes."""
    _tjek_konfig()
    out = {"base": BASE, "client": CLIENT}
    j = api_get("/baskets")   # UDEN page (page=1 giver 500 hos Shopbox)
    out["top_keys"] = list(j.keys()) if isinstance(j, dict) else "liste"
    pag = (j.get("meta") or {}).get("pagination") if isinstance(j, dict) else None
    if isinstance(pag, dict):
        pag = {k: (v if k != "links" else {kk: _saniter(vv) for kk, vv in (v or {}).items()})
               for k, v in pag.items()}
    out["pagination"] = pag
    data = (j.get("data") if isinstance(j, dict) else j) or []
    out["antal_side1"] = len(data)
    if data:
        b = data[0]
        out["basket_keys"] = list(b.keys())
        out["gaettet_dato"] = _dato_af_basket(b)
        out["gaettet_tid"] = _tid_af_basket(b)
        out["sales_type_paa_liste"] = type(b.get("sales")).__name__
        out["sales_vaerdi"] = str(b.get("sales"))[:120]
        # Hent basket i detaljer — linjerne ligger måske kun dér
        det = api_try(f"/baskets/{b.get('uid')}")
        out["detalje_status"] = det["status"]
        try:
            dj = requests.get(f"{BASE}/baskets/{b.get('uid')}",
                              params={"accessToken": _access_token(), "client": CLIENT},
                              timeout=40).json()
            db = dj.get("data") if isinstance(dj, dict) else dj
            if isinstance(db, list):
                db = db[0] if db else {}
            out["detalje_keys"] = list(db.keys()) if isinstance(db, dict) else str(type(db))
            dl = _linjer_i_basket(db) if isinstance(db, dict) else []
            out["detalje_antal_linjer"] = len(dl)
            if dl:
                out["linje_keys"] = list(dl[0].keys())
                out["linje_eksempel"] = dl[0]
            elif isinstance(db, dict) and isinstance(db.get("sales"), (list, dict)):
                out["sales_i_detalje"] = str(db.get("sales"))[:300]
        except Exception as e:
            out["detalje_fejl"] = str(e)[:100]
    def _dump(path, **p):
        try:
            jj = requests.get(f"{BASE}{path}",
                              params={"accessToken": _access_token(), "client": CLIENT, **p},
                              timeout=40).json()
            d = (jj.get("data") or jj.get("collection") or jj.get("items")) if isinstance(jj, dict) else jj
            info = {"top_keys": list(jj.keys()) if isinstance(jj, dict) else str(type(jj))}
            if isinstance(d, list) and d:
                info["antal"] = len(d); info["item_keys"] = list(d[0].keys())
                info["eksempel"] = {k: v for k, v in d[0].items() if k not in ("customer", "account")}
            elif isinstance(d, dict):
                info["keys"] = list(d.keys()); info["eksempel"] = str(d)[:400]
            else:
                info["data"] = str(d)[:200]
            return info
        except Exception as e:
            return {"fejl": str(e)[:120]}

    def _antal_items(**p):
        try:
            jj = requests.get(f"{BASE}/baskets/top-item-sales",
                              params={"accessToken": _access_token(), "client": CLIENT, **p},
                              timeout=40).json()
            c = jj.get("collection") if isinstance(jj, dict) else None
            return len(c) if isinstance(c, list) else "ingen collection"
        except Exception as e:
            return "fejl:" + str(e)[:40]

    # GENNEMBRUD: /saved-reports viser Varesalgsrapporten. Find download-stien.
    liste = _dump("/saved-reports")
    out["saved_reports"] = liste
    # find nyeste Varesalgsrapport-uid
    uid = None
    try:
        jj = requests.get(f"{BASE}/saved-reports",
                          params={"accessToken": _access_token(), "client": CLIENT},
                          timeout=40).json()
        out["rapport_navne"] = [f'{it.get("crdate_formatted")} · {it.get("name")}'
                                for it in (jj.get("data") or [])]
        for it in (jj.get("data") or []):
            if "varesalg" in str(it.get("name", "")).lower():
                uid = it.get("uid"); out["valgt_rapport"] = it.get("name"); break
    except Exception as e:
        out["uid_fejl"] = str(e)[:100]

    def _raw(_endpoint, **p):
        try:
            r = requests.get(f"{BASE}{_endpoint}",
                             params={"accessToken": _access_token(), "client": CLIENT, **p},
                             timeout=40, allow_redirects=False)
            return {"status": r.status_code,
                    "ctype": r.headers.get("content-type", "")[:40],
                    "location": _saniter(r.headers.get("location", ""))[:200],
                    "krop": _saniter(r.text[:200])}
        except Exception as e:
            return {"fejl": str(e)[:100]}

    def _raw_base(base, _endpoint, **p):
        try:
            r = requests.get(f"{base}{_endpoint}",
                             params={"accessToken": _access_token(), "client": CLIENT, **p},
                             timeout=40, allow_redirects=False)
            return {"status": r.status_code,
                    "ctype": r.headers.get("content-type", "")[:40],
                    "location": _saniter(r.headers.get("location", ""))[:200],
                    "krop": _saniter(r.text[:250])}
        except Exception as e:
            return {"fejl": str(e)[:100]}

    ig = date.today()
    fra = (ig - timedelta(days=7)).isoformat()
    til = ig.isoformat()
    rep = {}
    # /reports med forskellige type+dato-kombinationer — leder efter varesalgs-data direkte
    for t in ("item", "items", "item-sales", "product", "products", "varesalg", "sales", "1"):
        r = _raw_base("https://api.shopbox.com/api/v3", "/reports",
                      type=t, **{"from": fra, "to": til})
        rep[f"type={t}"] = f'{r.get("status")} {r.get("ctype","")[:20]} :: {r.get("krop","")[:90]}'
    # /reports helt uden ekstra params (vis fejl-krop)
    r0 = _raw_base("https://api.shopbox.com/api/v3", "/reports")
    rep["ingen"] = f'{r0.get("status")} :: {r0.get("krop","")[:120]}'
    out["reports_test"] = rep
    return out


def inspect():
    d = inspect_data()
    print(json.dumps(d, ensure_ascii=False, indent=1)[:2500])


def _inspect_gammel():
    _tjek_konfig()
    print(f"Base: {BASE}  ·  client: {CLIENT}\n")
    j = api_get("/baskets", page=1)
    print("Top-level nøgler:", list(j.keys()))
    data = j.get("data") or j.get("baskets") or (j if isinstance(j, list) else [])
    print("Antal baskets i side 1:", len(data))
    if not data:
        print("Ingen baskets returneret — tjek client-id og token.")
        return
    b = data[0]
    print("\nBASKET-nøgler:", list(b.keys()))
    print("  gættet dato :", _dato_af_basket(b))
    print("  gættet tid  :", _tid_af_basket(b))
    linjer = _linjer_i_basket(b)
    print("  varelinjer i basket:", len(linjer),
          "(hvis 0 → linjerne hentes måske separat pr. basket)")
    if linjer:
        print("  LINJE-nøgler:", list(linjer[0].keys()))
    print("\nRå første basket (uddrag):")
    print(json.dumps(b, ensure_ascii=False, indent=1)[:1500])
    # Test hvilket dato-parameter der filtrerer
    i_gaar = (date.today() - timedelta(days=1)).isoformat()
    print(f"\nTester dato-filtre mod {i_gaar} (antal baskets):")
    for p in ("from", "to", "date", "dateFrom", "startDate", "crdate_from", "created_from"):
        try:
            jj = api_get("/baskets", page=1, **{p: i_gaar})
            n = len(jj.get("data") or [])
            print(f"  ?{p}={i_gaar:<12} → {n}")
        except Exception as e:
            print(f"  ?{p}= … fejl: {str(e)[:50]}")


# ── Hentning + mapping ────────────────────────────────────────────────────────

def hent_baskets_for(datoer: set) -> list:
    """Paginér gennem baskets og behold dem hvis dato er i sættet.
    Klient-side dato-filter → uafhængigt af hvilket query-param API'et bruger."""
    maal = set(datoer)
    ud, side = [], 1
    tomme = 0
    while side <= 200:
        j = api_get("/baskets", page=side)
        data = j.get("data") or (j if isinstance(j, list) else [])
        if not data:
            break
        ramt = 0
        for b in data:
            d = _dato_af_basket(b)
            if d in maal:
                ud.append(b); ramt += 1
        # Stop hvis vi er kommet forbi de ønskede dage (nyeste-først antaget)
        aeldste = min((_dato_af_basket(b) or "9999") for b in data)
        if aeldste < min(maal):
            tomme += 1
            if tomme >= 2:
                break
        side += 1
    return ud


def map_til_transaktioner(baskets: list) -> list:
    trans = []
    for b in baskets:
        if b.get("canceled"):
            continue
        d = _dato_af_basket(b)
        if not d:
            continue
        tid = _tid_af_basket(b)
        bon = str(b.get("uid") or b.get("id") or b.get("basket") or "")
        for l in _linjer_i_basket(b):
            navn = str(l.get("product_name") or l.get("name") or "").strip()
            if not navn:
                continue
            trans.append({
                "dato":         d,
                "varenummer":   str(l.get("product") or l.get("sku") or "").strip(),
                "varenavn":     navn,
                "kategori":     str(l.get("category") or l.get("category_name") or "").strip(),
                "antal":        int(_f(l.get("quantity") or 1)),
                "omsætning":    _f(l.get("total") or l.get("amount") or 0, BELOEB_DIVISOR),
                "kostpris":     0,      # dashboardet udleder kostpris fra varestamdata
                "avance":       0,
                "avance_pct":   0,
                "time_start":   tid,
                "bon_nr":       bon,
            })
    return trans


def main():
    args = sys.argv[1:]
    if "--inspect" in args:
        inspect(); return
    _tjek_konfig()

    if "--dato" in args:
        datoer = {args[args.index("--dato") + 1]}
    elif "--dage" in args:
        n = int(args[args.index("--dage") + 1])
        datoer = {(date.today() - timedelta(days=i)).isoformat() for i in range(n)}
    else:
        datoer = {date.today().isoformat(), (date.today() - timedelta(days=1)).isoformat()}

    print(f"Henter baskets for {len(datoer)} dato(er): {sorted(datoer)}")
    baskets = hent_baskets_for(datoer)
    trans = map_til_transaktioner(baskets)
    print(f"  {len(baskets)} baskets → {len(trans)} salgslinjer")
    if not trans:
        print("  Ingen linjer — kør 'py shopbox_sync.py --inspect' for at tjekke formatet.")
        return

    if "--dry" in args:
        print("  (--dry) eksempel-linje:", json.dumps(trans[0], ensure_ascii=False))
        return

    r = requests.post(f"{RAILWAY_URL}/api/salg/ingest",
                      json={"secret": WEBHOOK_SECRET, "transaktioner": trans}, timeout=120)
    r.raise_for_status()
    res = r.json()
    print(f"OK — {res.get('raekker')} linjer indlæst for dage {res.get('dage')}")


if __name__ == "__main__":
    main()


# ── Diagnose: gemmes kvitterings-modtager (mail/tlf) på bonen? ────────────────

_KUNDE_NOEGLE_RE = re.compile(r"mail|phone|mobil|sms|receipt|recipient|customer|subscrib", re.I)
_EMAIL_RE = re.compile(r"[^@\s]+@[^@\s]+\.[a-z]{2,}", re.I)


def _mask(v) -> str:
    """Vis kun typen af en værdi — aldrig kundedata i klartekst."""
    s = str(v).strip()
    if _EMAIL_RE.fullmatch(s):
        return "email(" + s.split("@")[-1].split(".")[-1] + ")"
    cifre = re.sub(r"\D", "", s)
    if len(cifre) >= 8 and len(cifre) >= len(s) - 4:
        return f"tlf({len(cifre)} cifre)"
    return f"{type(v).__name__}({len(s)} tegn)"


def _find_kundefelter(obj, sti="", ud=None) -> dict:
    """Gå rekursivt gennem en bon og notér ikke-tomme felter der ligner kundedata."""
    ud = {} if ud is None else ud
    if isinstance(obj, dict):
        for k, v in obj.items():
            _find_kundefelter(v, f"{sti}.{k}" if sti else str(k), ud)
    elif isinstance(obj, list):
        for v in obj[:5]:
            _find_kundefelter(v, sti + "[]", ud)
    elif obj not in (None, "", 0, "0", False):
        sidste = sti.split(".")[-1]
        if _KUNDE_NOEGLE_RE.search(sidste) or (isinstance(obj, str) and _EMAIL_RE.search(obj)):
            ud[sti] = _mask(obj)
    return ud


def kunde_diagnose(sider: int = 10) -> dict:
    """Tæl hvor mange af de seneste bonner der har kunde/mail/tlf tilknyttet.
    Returnerer kun antal og maskerede typer — ingen kundedata."""
    _tjek_konfig()
    sider = max(1, min(int(sider), 30))
    out = {"sider": sider, "bonner": 0, "med_customer": 0, "med_name": 0,
           "med_extra_data": 0, "felt_fund": {}, "extra_data_noegler": {}}
    med_kunde = []
    datoer = []
    for side in range(1, sider + 1):
        try:
            j = api_get("/baskets") if side == 1 else api_get("/baskets", page=side)
        except SystemExit as e:
            out.setdefault("side_fejl", []).append(f"side {side}: {str(e)[:120]}")
            break
        data = (j.get("data") if isinstance(j, dict) else j) or []
        if not data:
            break
        for b in data:
            out["bonner"] += 1
            d = _dato_af_basket(b)
            if d:
                datoer.append(d)
            if b.get("customer"):
                out["med_customer"] += 1
                med_kunde.append(b)
            if b.get("name"):
                out["med_name"] += 1
            ed = b.get("extra_data")
            if ed:
                out["med_extra_data"] += 1
                if isinstance(ed, str):
                    try:
                        ed = json.loads(ed)
                    except Exception:
                        ed = {"(tekst)": ed}
                if isinstance(ed, dict):
                    for k in ed:
                        out["extra_data_noegler"][k] = out["extra_data_noegler"].get(k, 0) + 1
            for sti, typ in _find_kundefelter(b).items():
                noegle = f"{sti} = {typ}"
                out["felt_fund"][noegle] = out["felt_fund"].get(noegle, 0) + 1
    if datoer:
        out["periode"] = f"{min(datoer)} .. {max(datoer)}"

    # Slå op til 5 bonner med kunde op i detaljer — har kunden mail/tlf?
    detaljer = []
    for b in med_kunde[:5]:
        try:
            dj = api_get("/baskets/by-order-hash", orderHash=b.get("order_hash"))
            db = dj.get("data") if isinstance(dj, dict) and "data" in dj else dj
            c = (db or {}).get("customer0") or {}
            detaljer.append({
                "dato": _dato_af_basket(b),
                "customer0_noegler": sorted(c.keys()) if isinstance(c, dict) else str(type(c)),
                "har_mail": bool(isinstance(c, dict) and c.get("mail")),
                "har_phone": bool(isinstance(c, dict) and c.get("phone")),
                "har_name": bool(isinstance(c, dict) and c.get("name")),
                "kunde_oprettet": (c.get("crdate_formatted") if isinstance(c, dict) else None),
                "detalje_kundefelter": _find_kundefelter(db or {}),
            })
        except SystemExit as e:
            detaljer.append({"fejl": str(e)[:150]})
    out["kunde_detaljer"] = detaljer

    # Kunderegisteret: hvor mange, hvor nye, og har de mail/tlf?
    try:
        cj = api_get("/customers")
        cd = (cj.get("data") if isinstance(cj, dict) else cj) or []
        pag = (cj.get("meta") or {}).get("pagination") if isinstance(cj, dict) else None
        out["kunderegister"] = {
            "total": (pag or {}).get("total"),
            "paa_side1": len(cd),
            "med_mail": sum(1 for c in cd if c.get("mail")),
            "med_phone": sum(1 for c in cd if c.get("phone")),
            "med_name": sum(1 for c in cd if c.get("name")),
            "oprettet_datoer": sorted({str(c.get("crdate_formatted", ""))[:10] for c in cd})[-8:],
            "noegler": sorted(cd[0].keys()) if cd else [],
        }
    except SystemExit as e:
        out["kunderegister"] = {"fejl": str(e)[:150]}
    return out


# ── Loyalitets-app: send bonner med kunde-mail, så appen kan give stempler ────

LOYALITET_URL = os.environ.get("LOYALITET_URL", "https://organicmarket-greve.floot.app").rstrip("/")
LOYALITET_API_KEY = os.environ.get("LOYALITET_API_KEY", "").strip()  # Floot API-nøgle til credit-indløsning
_SENDTE_BONNER: set = set()
_INDLOEST_CREDITS: set = set()  # Track hvilke bonner vi allerede har indløst credits for


def _nulstil_token():
    """Login-token kan udløbe — tving nyt login ved næste kald."""
    global TOKEN
    TOKEN = os.environ.get("SHOPBOX_TOKEN", "")


_SKU_FELTER = ("sku", "product_number", "productNumber", "product_no", "item_number",
               "number", "plu", "varenummer", "product_sku")


def _er_gratis_broed(linje: dict) -> bool:
    """Er linjen butikkens 0-kr.-vare for gratis brød?
    Varen kendes på SKU (GRATIS_BROED_SKU, evt. flere adskilt med komma). Er SKU ikke
    sat, bruges varenavnet (GRATIS_BROED_NAVN, standard "gratis brød"). Andre 0-kr.-linjer
    (rabatter, gaver, velkomstkaffe) tæller ikke."""
    skuer = {s.strip() for s in os.environ.get("GRATIS_BROED_SKU", "").split(",") if s.strip()}
    if skuer:
        for felt in _SKU_FELTER:
            v = linje.get(felt)
            if v is None or v == "":
                continue
            s = str(v).strip()
            if s in skuer or s.split(".")[0] in skuer:   # "10500.0" ~ "10500"
                return True
        return False
    navn = os.environ.get("GRATIS_BROED_NAVN", "gratis brød").strip().lower()
    return bool(navn) and navn in str(linje.get("product_name") or linje.get("name") or "").lower()


def _indloes_credits(bonner: list) -> dict:
    """Find bonner, hvor kunden har valgt 0-kr.-varen for gratis brød, og registrér
    indløsningen i loyalitets-appen. Gælder også bonner med total 0 kr. (kun det gratis brød).
    Appen trækker aldrig mere, end kunden har tilgode, og kun én gang pr. bon."""
    secret = os.environ.get("SHOPBOX_INGEST_SECRET", "").strip() or LOYALITET_API_KEY
    if not secret:
        return {"ok": True, "indloest": 0, "fejl": ["SHOPBOX_INGEST_SECRET mangler"]}

    indloest = 0
    fejl = []

    for b in bonner:
        oh = b.get("order_hash")
        if not oh or oh in _INDLOEST_CREDITS or b.get("canceled"):
            continue

        try:
            dj = api_get("/baskets/by-order-hash", orderHash=oh)
            db = dj.get("data") if isinstance(dj, dict) and "data" in dj else dj
            c = (db or {}).get("customer0") or {}
            mail = str(c.get("mail") or "").strip() if isinstance(c, dict) else ""
            linjer = _linjer_i_basket(db or {})

            gratis = []
            for l in linjer:
                beloeb = _f(l.get("total") or l.get("amount") or 0, BELOEB_DIVISOR)
                antal = int(_f(l.get("quantity") or 1))
                if beloeb == 0 and antal > 0 and _er_gratis_broed(l):
                    gratis.append((l, antal))
            gratis_antal = sum(a for _, a in gratis)

            if gratis_antal == 0 or "@" not in mail:
                _INDLOEST_CREDITS.add(oh)      # intet at indløse — tjek ikke bonen igen
                continue

            payload = {
                "orderHash": oh,
                "mail": mail,
                "credits": gratis_antal,
                "varenavn": ", ".join(str(l.get("product_name") or "") for l, _ in gratis),
            }
            r = requests.post(f"{LOYALITET_URL}/_api/kunde/indfri",
                              headers={"X-Webhook-Secret": secret}, json=payload, timeout=30)
            if r.ok or r.status_code == 404:   # 404 = mailen har intet stempelkort
                if r.ok:
                    indloest += int((r.json() or {}).get("creditsRedeemed") or 0)
                _INDLOEST_CREDITS.add(oh)
            else:
                fejl.append(f"{oh}: HTTP {r.status_code}")
        except SystemExit as e:
            fejl.append(f"{oh}: {str(e)[:80]}")
        except Exception as e:
            fejl.append(f"{oh}: {type(e).__name__}")

    return {"ok": len(fejl) == 0, "indloest": indloest, "fejl": fejl if fejl else None}


def _dagens_lager():
    """Dagens restlager pr. kategori og vare til loyalitets-appen (samme tal som
    'Rest i dag pr. kategori' i dashboardet). Kage holdes ude. Kun rest sendes —
    ikke bestilt/solgt."""
    try:
        import database
        from zoneinfo import ZoneInfo
        idag = datetime.now(ZoneInfo("Europe/Copenhagen")).strftime("%Y-%m-%d")
        d = database.hent_dagens_rest_kategori(idag) or {}
        kategorier = []
        for k in d.get("kategorier") or []:
            navn = str(k.get("kategori") or "")
            if not navn or navn.strip().lower().startswith("kage"):
                continue
            varer = [{"navn": v.get("varenavn"), "rest": max(0, int(round(v.get("rest") or 0)))}
                     for v in (k.get("varer") or [])
                     if v.get("type") == "vare" and (v.get("bestilt") or 0) > 0]
            if not varer:
                continue
            kategorier.append({"kategori": navn,
                               "rest": max(0, int(round(k.get("rest") or 0))),
                               "varer": varer})
        if not kategorier:
            return None
        return {"dato": d.get("dato") or idag, "kategorier": kategorier}
    except Exception as e:
        print(f"[Loyalitet-sync] lager-fejl: {str(e)[:120]}")
        return None


def send_lager_til_loyalitet() -> dict:
    """Send dagens restlager til loyalitets-appen uafhængigt af bon-synkroniseringen.
    Er der intet lager i dag, sendes en tom liste, så appen ikke viser et gammelt tal."""
    secret = os.environ.get("SHOPBOX_INGEST_SECRET", "").strip()
    if not secret:
        return {"ok": False, "fejl": "SHOPBOX_INGEST_SECRET mangler"}
    lager = _dagens_lager()
    if not lager:
        from zoneinfo import ZoneInfo
        lager = {"dato": datetime.now(ZoneInfo("Europe/Copenhagen")).strftime("%Y-%m-%d"),
                 "kategorier": []}
    try:
        r = requests.post(f"{LOYALITET_URL}/_api/shopbox/kvittering",
                          json={"kvitteringer": [], "lager": lager},
                          headers={"X-Webhook-Secret": secret}, timeout=60)
    except Exception as e:
        return {"ok": False, "fejl": f"{type(e).__name__}: {str(e)[:150]}"}
    if not r.ok:
        return {"ok": False, "fejl": f"app svarede HTTP {r.status_code}: {r.text[:150]}"}
    return {"ok": True, "kategorier": len(lager["kategorier"])}


def send_kvitteringer_til_loyalitet(sider: int = 3, alle: bool = False) -> dict:
    """Find de seneste bonner med kunde (= mail tastet for kvittering) og aflevér
    dem til loyalitets-appen. Appen dedup'er på order_hash, så gentagelser er harmløse.
    Returnerer kun antal — ingen kundedata."""
    secret = os.environ.get("SHOPBOX_INGEST_SECRET", "").strip()
    if not secret:
        return {"ok": False, "fejl": "SHOPBOX_INGEST_SECRET mangler"}
    _tjek_konfig()
    sider = max(1, min(int(sider), 30))
    ud = {"ok": True, "bonner_set": 0, "med_kunde": 0, "uden_mail": 0, "sendt": 0}

    kandidater = []
    indloes_kandidater = []     # bonner med kunde, også dem på 0 kr. (kun gratis brød)
    for side in range(1, sider + 1):
        j = api_get("/baskets") if side == 1 else api_get("/baskets", page=side)
        data = (j.get("data") if isinstance(j, dict) else j) or []
        if not data:
            break
        for b in data:
            ud["bonner_set"] += 1
            oh = b.get("order_hash")
            if not b.get("customer") or not oh or b.get("canceled"):
                continue
            if oh not in _INDLOEST_CREDITS and _f(b.get("total_amount")) >= 0:
                indloes_kandidater.append(b)
            if _f(b.get("total_amount")) <= 0:      # returbon / 0-kr.-bon giver ikke stempel
                continue
            ud["med_kunde"] += 1
            if alle or oh not in _SENDTE_BONNER:
                kandidater.append(b)

    kvitteringer = []
    for b in kandidater:
        dj = api_get("/baskets/by-order-hash", orderHash=b.get("order_hash"))
        db = dj.get("data") if isinstance(dj, dict) and "data" in dj else dj
        c = (db or {}).get("customer0") or {}
        mail = str(c.get("mail") or "").strip() if isinstance(c, dict) else ""
        if "@" not in mail:
            ud["uden_mail"] += 1
            _SENDTE_BONNER.add(b.get("order_hash"))
            continue
        kvitteringer.append({
            "orderHash": b.get("order_hash"),
            "mail": mail,
            "total": _f(b.get("total_amount"), BELOEB_DIVISOR),
            "tid": b.get("crdate") or b.get("tstamp"),
        })

    # Varelinjer fra salgsrapporten, så kunden kan se hvad der blev købt.
    # Rapporten kommer med op til ~10 min. forsinkelse — bonner uden linjer
    # sendes igen ved næste kørsel, indtil linjerne er der.
    try:
        import database
        linjer = database.hent_bon_linjer([k["orderHash"] for k in kvitteringer])
    except Exception:
        linjer = {}
    for k in kvitteringer:
        k["varer"] = linjer.get(k["orderHash"], [])
    ud["med_varer"] = sum(1 for k in kvitteringer if k["varer"])

    lager = _dagens_lager()
    ud["lager_kategorier"] = len(lager["kategorier"]) if lager else 0

    # Indløs credits fra 0-kr varer (gratis brød)
    credit_res = _indloes_credits(indloes_kandidater)
    ud["credits_indloest"] = credit_res.get("indloest", 0)
    if credit_res.get("fejl"):
        ud.setdefault("credit_fejl", []).extend(credit_res["fejl"])
        print(f"[Loyalitet-sync] credit-fejl: {credit_res['fejl']}")

    if kvitteringer or lager or ud.get("credits_indloest", 0) > 0:
        r = requests.post(f"{LOYALITET_URL}/_api/shopbox/kvittering",
                          json={"kvitteringer": kvitteringer, "lager": lager},
                          headers={"X-Webhook-Secret": secret}, timeout=60)
        if not r.ok:
            return {**ud, "ok": False, "fejl": f"app svarede HTTP {r.status_code}: {r.text[:150]}"}
        try:
            svar = r.json()
        except Exception:
            return {**ud, "ok": False, "fejl": "app svarede ikke JSON"}
        ud["sendt"] = len(kvitteringer)
        ud["nye_i_app"] = svar.get("nye")
        ud["stempler_givet"] = svar.get("stempler")
        ud["lager_gemt"] = svar.get("lagerGemt")
        _SENDTE_BONNER.update(k["orderHash"] for k in kvitteringer if k["varer"])
    return ud


def loyalitet_sync(sider: int = 3, alle: bool = False) -> dict:
    """Som send_kvitteringer_til_loyalitet, men med ét nyt login-forsøg ved udløbet token."""
    for forsoeg in (1, 2):
        try:
            return send_kvitteringer_til_loyalitet(sider, alle)
        except SystemExit as e:
            if forsoeg == 1 and "401" in str(e):
                _nulstil_token()
                continue
            return {"ok": False, "fejl": str(e)[:200]}
        except Exception as e:
            return {"ok": False, "fejl": f"{type(e).__name__}: {str(e)[:200]}"}
