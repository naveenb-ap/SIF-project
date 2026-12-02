"""SIF NFO watch, built from AMFI.

Finds every SIF investment strategy whose NFO is open now, opens soon, or closed
in the last two weeks (and has not reopened yet), using:

  * strategy list and launch dates   /api/investment-strategy-detail?sif_id=
  * NFO window and minimum           /api/sif-nfo?Scheme_Id=&sifId=
  * reopening date                   the strategy's information document on portal.amfiindia.com

Writes landing/nfo-data.json. Called by build_pulse.py (so the nightly refresh
updates it), and can be run on its own: python3 tools/build_nfo.py
"""
import concurrent.futures as cf
import datetime as dt
import html
import json
import pathlib
import re
import subprocess
import tempfile
import urllib.request

API = "https://www.amfiindia.com/api"
ROOT = pathlib.Path(__file__).resolve().parent.parent
OUT = ROOT / "landing/nfo-data.json"
IST = dt.timedelta(hours=5, minutes=30)
CATS = {"Hybrid Long-Short Fund": "Hybrid Long-Short", "Equity Ex-Top 100 Long-Short Fund": "Equity Ex-Top 100",
        "Equity Long-Short Fund": "Equity Long-Short", "Active Asset Allocator Long-Short Fund": "Active Asset Allocator",
        "Sector Rotation Long-Short Fund": "Sector Rotation"}
# fund house from the AMC website AMFI lists for the strategy
AMC_BY_SITE = {"edelweissmf": "Edelweiss", "hdfcfund": "HDFC", "icicipruamc": "ICICI Prudential", "kotakmf": "Kotak Mahindra",
               "mahindramanulife": "Mahindra Manulife", "nuvamamutualfund": "Nuvama", "sbimf": "SBI", "quantmutual": "Quant",
               "adityabirlacapital": "Aditya Birla Sun Life", "unionmf": "Union", "bandhanmutual": "Bandhan", "itiamc": "ITI",
               "360.one": "360 ONE", "franklintempleton": "Franklin Templeton", "invescomutualfund": "Invesco", "tatamutualfund": "Tata",
               "wealthcompanymf": "The Wealth Company", "miraeassetmf": "Mirae Asset", "jioblackrock": "Jio BlackRock",
               "assetmanagement.hsbc": "HSBC", "sundarammutual": "Sundaram", "alphagrep": "AlphaGrep", "dspim": "DSP",
               "axismf": "Axis", "nipponindiamf": "Nippon India", "uti": "UTI", "motilaloswalmf": "Motilal Oswal"}
WINDOW_BACK, WINDOW_AHEAD, CLOSED_KEEP = 45, 75, 14


def get(path, tries=4):
    """AMFI refuses bursts from some hosts (GitHub runners), so retry with backoff."""
    import time
    for k in range(tries):
        try:
            req = urllib.request.Request(API + path, headers={"Accept": "application/json", "User-Agent": "Mozilla/5.0"})
            with urllib.request.urlopen(req, timeout=60) as r:
                return json.load(r)
        except Exception:
            if k == tries - 1:
                raise
            time.sleep(2 * (k + 1))


def day(s):
    """AMFI timestamps are midnight IST written in UTC (…T18:30Z) or midnight UTC; both give the IST date."""
    return (dt.datetime.fromisoformat(s.replace("Z", "+00:00")) + IST).date() if s else None


def norm(name):
    return re.sub(r"[^a-z0-9]", "", re.sub(r"\s+fund$", "", (name or "").strip().lower()))


def amc_of(site):
    s = (site or "").lower()
    return next((v for k, v in AMC_BY_SITE.items() if k in s), "")


def short_cat(desc):
    return CATS.get((desc or "").split(" - ")[-1].strip(), (desc or "").split(" - ")[-1].strip())


def min_amt(s):
    m = re.search(r"\d[\d,]*", s or "")
    n = int(m.group(0).replace(",", "")) if m else 0
    if n and n % 100000 == 0:
        return "₹%d lakh" % (n // 100000) if n < 10000000 else "₹%g crore" % (n / 10000000)
    return (s or "").strip()


def reopen_date(pdf_url):
    """'Investment Strategy re-opens on: December 10, 2026' from the AMFI-hosted information document."""
    try:
        with urllib.request.urlopen(urllib.request.Request(pdf_url, headers={"User-Agent": "Mozilla/5.0"}), timeout=60) as r:
            data = r.read()
        with tempfile.NamedTemporaryFile(suffix=".pdf") as f:
            f.write(data); f.flush()
            txt = subprocess.run(["pdftotext", "-l", "3", f.name, "-"], capture_output=True, text=True, timeout=60).stdout
        m = re.search(r"re-?\s*opens?\s*(?:on)?\s*:?\s*([A-Z][a-z]+\s+\d{1,2},?\s+\d{4}|\d{1,2}\s+[A-Z][a-z]+,?\s+\d{4})", txt, flags=re.I)
        if m:
            t = m.group(1).replace(",", "")
            for fmt in ("%B %d %Y", "%d %B %Y", "%b %d %Y", "%d %b %Y"):
                try:
                    return dt.datetime.strptime(t, fmt).date()
                except ValueError:
                    pass
    except Exception:
        pass
    return None


def build(today=None):
    today = today or (dt.datetime.now(dt.timezone.utc) + IST).date()

    errors = 0
    try:
        prev = {r["id"]: r for r in json.loads(OUT.read_text()).get("items", [])}
    except Exception:
        prev = {}

    def detail(i):
        try:
            return i, get("/investment-strategy-detail?sif_id=%d" % i).get("data") or [], True
        except Exception:
            return i, [], False

    cands = []
    with cf.ThreadPoolExecutor(3) as ex:
        for i, rows, ok in ex.map(detail, range(1, 131)):
            errors += 0 if ok else 1
            for x in rows:
                ld = day(x.get("Launch_Date"))
                if ld and today - dt.timedelta(days=WINDOW_BACK) <= ld <= today + dt.timedelta(days=WINDOW_AHEAD):
                    cands.append((i, x, ld))

    live = set()
    try:
        live = {norm(f["name"]) for f in json.loads((ROOT / "landing/pulse-data.json").read_text())["funds"]}
    except Exception:
        pass
    items = []
    for i, x, ld in cands:
        sid = x.get("scheme_id")
        n = {}
        try:
            for g in get("/sif-nfo?Scheme_Id=%s&sifId=%d" % (sid, i)).get("NewFundOffer") or []:
                for it in g.get("items") or []:
                    if it.get("Scheme_Id") == sid:
                        n = it
        except Exception:
            errors += 1
        p0 = prev.get(sid) or {}
        opn = day(n.get("New_Fund_Launch_Date")) or (dt.date.fromisoformat(p0["open"]) if p0.get("open") else ld)
        cls = day(n.get("New_Fund_Offer_Closure_Date")) or (dt.date.fromisoformat(p0["close"]) if p0.get("close") else None)
        if not cls and opn <= today and norm(x.get("Scheme_Name")) in live:
            continue  # no NFO record and the strategy already trades
        if cls and cls < today - dt.timedelta(days=CLOSED_KEEP):
            continue
        doc = n.get("infoDocumentUrl") or "https://portal.amfiindia.com/spages/%s.pdf" % sid
        reo = (reopen_date(doc) or (dt.date.fromisoformat(p0["reopen"]) if p0.get("reopen") else None)) if cls and cls < today else None
        if reo and reo <= today:
            continue
        if cls and cls < today and not reo and norm(x.get("Scheme_Name")) in live:
            continue  # closed NFO that already trades with a daily NAV
        name = re.sub(r"\s+Fund$", "", (x.get("Scheme_Name") or n.get("Investment_Strategy") or "").strip())
        items.append({"name": name, "amc": amc_of(x.get("AMC_Website") or n.get("For_Further_Details_Please_Visit_Website")),
                      "cat": short_cat(x.get("SchemeCat_Desc") or n.get("Category")),
                      "type": "Interval" if "interval" in (x.get("SchemeType_Desc") or "").lower() else "Open-ended",
                      "open": opn.isoformat(), "close": cls.isoformat() if cls else None, "reopen": reo.isoformat() if reo else None,
                      "min": min_amt(n.get("Minimum_Subscription_Amount") or x.get("Scheme_min_amt")), "doc": doc, "id": sid})
    # AMFI refused some requests: keep yesterday's entries that are still current rather than dropping them
    if errors:
        have = {r["id"] for r in items}
        for sid, r in prev.items():
            c = dt.date.fromisoformat(r["close"]) if r.get("close") else None
            ro = dt.date.fromisoformat(r["reopen"]) if r.get("reopen") else None
            if sid not in have and (c is None or c >= today - dt.timedelta(days=CLOSED_KEEP)) and not (ro and ro <= today):
                items.append(r)
        print("NFO watch: %d AMFI requests failed; kept earlier entries where needed" % errors)
    items.sort(key=lambda r: (r["open"], r["name"]))
    data = {"asof": today.isoformat(), "items": items}
    OUT.write_text(json.dumps(data, ensure_ascii=False, indent=1))
    return data


# ---------- HTML, shared by the landing page and the dashboard page

def _d(s):
    return dt.date.fromisoformat(s).strftime("%-d %b") if s else ""


def status(r, today):
    o = dt.date.fromisoformat(r["open"]); c = dt.date.fromisoformat(r["close"]) if r["close"] else None
    if today < o:
        return "soon", "Opens " + _d(r["open"])
    if c is None or today <= c:
        return "open", "Open now" + (" · closes " + _d(r["close"]) if c else "")
    return "closed", "NFO closed " + _d(r["close"]) + (" · reopens " + _d(r["reopen"]) if r["reopen"] else "")


def render(data):
    """Rows plus a one-line caption. Status is re-checked in the browser against the viewer's date."""
    items = data.get("items") or []
    if not items:
        return "", "No SIF NFO is open or announced right now."
    today = dt.date.fromisoformat(data["asof"])
    lo = min(dt.date.fromisoformat(r["open"]) for r in items)
    hi = max(dt.date.fromisoformat(r["close"] or r["open"]) for r in items)
    span = max(1, (hi - lo).days)
    pos = lambda s: round((dt.date.fromisoformat(s) - lo).days / span * 100, 1)
    esc = lambda t: html.escape(str(t), quote=True)
    rows = []
    for r in items:
        k, label = status(r, today)
        left = pos(r["open"]); width = max(4, pos(r["close"] or r["open"]) - left)
        rows.append(
            '<article class="nfo-row" data-open="%s" data-close="%s" data-reopen="%s">'
            '<span class="nfo-st %s">%s</span>'
            '<div class="nfo-main"><b>%s</b><small>%s · %s · %s · min %s</small></div>'
            '<div class="nfo-win"><span class="nfo-dates">%s – %s</span><i class="nfo-track"><em style="left:%s%%;width:%s%%"></em></i></div>'
            '<span class="nfo-cd"></span><a class="nfo-doc" href="%s" target="_blank" rel="noopener">Strategy document ↗</a></article>' % (
                r["open"], r["close"] or "", r["reopen"] or "", k, esc(label), esc(r["name"]), esc(r["amc"]), esc(r["cat"]), esc(r["type"]), esc(r["min"]),
                _d(r["open"]), _d(r["close"]) or "TBA", left, width, esc(r["doc"])))
    n_open = sum(1 for r in items if status(r, today)[0] == "open")
    n_soon = sum(1 for r in items if status(r, today)[0] == "soon")
    cap = "%d open now · %d opening soon · NFO windows %s to %s. Checked against AMFI on %s." % (n_open, n_soon, _d(lo.isoformat()), _d(hi.isoformat()), today.strftime("%-d %b %Y"))
    return "".join(rows), cap


CSS = """
.nfo-head { display: flex; justify-content: space-between; align-items: baseline; gap: 6px 14px; flex-wrap: wrap; margin-bottom: 10px; }
.nfo-list { display: grid; gap: 8px; }
.nfo-row { display: grid; grid-template-columns: 200px minmax(0, 1.4fr) minmax(0, 1fr) 120px auto; gap: 8px 16px; align-items: center; padding: 12px 14px; border: 1px solid var(--line, #E1E6EC); border-radius: 12px; background: #fff; }
.nfo-st { justify-self: start; font-size: 12px; font-weight: 700; padding: 4px 10px; border-radius: 999px; line-height: 1.35; }
.nfo-st.open { background: #E41F26; color: #fff; }
.nfo-st.soon { background: #E7EEF6; color: #0A4E9B; }
.nfo-st.closed { background: #EEF3F8; color: #5B6B86; }
.nfo-main b { display: block; color: var(--ink, #14181F); font-weight: 600; line-height: 1.3; }
.nfo-main small { color: var(--muted, #5B6B86); font-size: 12.5px; }
.nfo-win { display: grid; gap: 5px; }
.nfo-dates { font-size: 13px; font-weight: 600; color: #0A4E9B; font-variant-numeric: tabular-nums; }
.nfo-track { position: relative; display: block; height: 8px; border-radius: 99px; background: #EEF3F8; }
.nfo-track em { position: absolute; top: 0; bottom: 0; border-radius: 99px; background: #0A4E9B; }
.nfo-row:has(.nfo-st.open) .nfo-track em { background: #E41F26; }
.nfo-doc { font-size: 13px; font-weight: 600; color: #0A4E9B; white-space: nowrap; }
.nfo-cd { font-size: 12.5px; font-weight: 600; color: #5B6B86; font-variant-numeric: tabular-nums; }
.nfo-cd b { color: #E41F26; }
.nfo-note { font-size: 12px; color: var(--muted, #5B6B86); margin-top: 10px; }
@media (max-width: 860px) { .nfo-row { grid-template-columns: 1fr; } .nfo-doc { justify-self: start; } }
"""

# re-checks each row's status against the viewer's date (the page is rebuilt nightly, but a tab can stay open)
JS = r"""
(function nfoStatus(){
  const rows = document.querySelectorAll(".nfo-row"); if (!rows.length) return;
  const t = new Date(new Date().toLocaleString("en-US", {timeZone: "Asia/Kolkata"})); t.setHours(0,0,0,0);
  const D = s => s ? new Date(s + "T00:00:00") : null, f = s => D(s).toLocaleDateString("en-IN", {day: "numeric", month: "short"});
  rows.forEach(r => {
    const o = D(r.dataset.open), c = D(r.dataset.close), re = D(r.dataset.reopen), st = r.querySelector(".nfo-st");
    if (re && t >= re) { r.remove(); return; }
    if (t < o) { st.className = "nfo-st soon"; st.textContent = "Opens " + f(r.dataset.open); }
    else if (!c || t <= c) { st.className = "nfo-st open"; st.textContent = "Open now" + (c ? " · closes " + f(r.dataset.close) : ""); }
    else { st.className = "nfo-st closed"; st.textContent = "NFO closed " + f(r.dataset.close) + (re ? " · reopens " + f(r.dataset.reopen) : ""); }
  });
  // countdowns: to the open date, or to the end of the closing day (IST)
  const left = ms => { const m = Math.max(0, Math.floor(ms / 6e4)), d = Math.floor(m / 1440), h = Math.floor(m % 1440 / 60); return (d ? d + "d " : "") + h + "h " + (d ? "" : (m % 60) + "m"); };
  const cd = () => document.querySelectorAll(".nfo-row").forEach(r => {
    const el = r.querySelector(".nfo-cd"); if (!el) return;
    const now = Date.now(), o = new Date(r.dataset.open + "T00:00:00+05:30").getTime(), c = r.dataset.close ? new Date(r.dataset.close + "T23:59:59+05:30").getTime() : null;
    el.innerHTML = now < o ? "Opens in <b>" + left(o - now) + "</b>" : (c && now <= c) ? "Closes in <b>" + left(c - now) + "</b>" : "";
  });
  cd(); setInterval(cd, 60000);
})();
"""

if __name__ == "__main__":
    d = build()
    for r in d["items"]:
        print(r["open"], "→", r["close"], "| reopen", r["reopen"], "|", r["name"], "|", r["amc"], "|", r["cat"], "|", r["type"], "|", r["min"])
