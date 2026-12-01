#!/usr/bin/env python3
"""Scarica i post da LinkedIn (Member Data Portability API): aggiunge i nuovi a posts.json e riporta sul sito
le modifiche e le cancellazioni fatte su LinkedIn negli ultimi 28 giorni.

Richiede la variabile d'ambiente LINKEDIN_TOKEN (segreto del repository).
Stampa solo conteggi e titoli: i log di un repository pubblico sono visibili a tutti.
"""
import json, os, re, sys, unicodedata, urllib.request, urllib.error, urllib.parse
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import anonimizza  # nomi da non pubblicare mai

ROOT = Path(__file__).resolve().parent.parent
POSTS = ROOT / "posts.json"
API = "https://api.linkedin.com/rest/memberSnapshotData"
MIN_CHARS = 200

AREA_WORDS = {
    "Energia": ["energia", "energetic", "bollett", "pun", "arera", "gas", "ttf", "elettric", "rinnovabil", "fotovolta",
                "eolic", "petrolio", "carburant", "terna", "snam", "curtailment", "kwh", "mwh", "utility", "utilities",
                "transizione", "accumul", "rete elettrica", "luce", "energiacomune", "energia comune"],
    "Finanza": ["finanz", "cfo", "bce", "banc", "tassi", "inflazion", "debito", "deficit", "pil", "fisco", "fiscal",
                "irpef", "tasse", "cassa", "cash", "ebitda", "bilanci", "utili", "m&a", "acquisizion", "borsa",
                "piazza affari", "investiment", "previdenz", "pension", "tfr", "inps", "capitale circolante", "budget"],
    "Valori": ["leadership", "valori", "merito", "rispetto", "etica", "coerenza", "responsabilit", "gentilezza",
               "empatia", "team", "collaborator", "persone", "crescitapersonale", "mindset", "fiducia", "libertà"],
}


def log(*a):
    print(*a, flush=True)


DIAG = {}
# modifiche e cancellazioni fatte su LinkedIn, da riportare sul sito: {id numerico: (istante, testo)} e {id: istante}
CHANGES = {"update": {}, "delete": {}}


def fetch_shares(token):
    rows, start = [], 0
    while True:
        qs = urllib.parse.urlencode({"q": "criteria", "domain": "MEMBER_SHARE_INFO", "start": start})
        req = urllib.request.Request(f"{API}?{qs}", headers={
            "Authorization": f"Bearer {token}", "Linkedin-Version": "202312", "X-Restli-Protocol-Version": "2.0.0"})
        try:
            with urllib.request.urlopen(req, timeout=60) as r:
                data = json.load(r)
        except urllib.error.HTTPError as e:
            body = e.read().decode("utf-8", "replace")[:300]
            if e.code in (401, 403):
                log(f"ERRORE {e.code}: il token LinkedIn non è valido o è scaduto. Generane uno nuovo e aggiorna il segreto LINKEDIN_TOKEN.")
                log("Dettaglio:", body)
                sys.exit(1)
            if e.code == 404 or "No data found" in body:
                DIAG.setdefault("risposta_post", f"{e.code} {body[:160]}")
                break
            log(f"ERRORE {e.code} da LinkedIn:", body)
            sys.exit(1)
        DIAG.setdefault("risposta_post", f"200, elementi: {len(data.get('elements', []))}")
        page = []
        for el in data.get("elements", []):
            page.extend(dict(row, _fonte="copia") for row in el.get("snapshotData", []))
        rows.extend(page)
        nxt = [l for l in data.get("paging", {}).get("links", []) if l.get("rel") == "next"]
        if not page or not nxt:
            break
        start += 1
        if start > 200:
            break
    return rows


CHANGELOG = "https://api.linkedin.com/rest/memberChangeLogs"
POST_RESOURCES = {"ugcposts", "posts", "shares"}


def find_text(obj):
    """Cerca il testo del post dentro l'attività (formati ugcPosts e posts)."""
    if isinstance(obj, dict):
        for key in ("shareCommentary", "commentary"):
            v = obj.get(key)
            if isinstance(v, str) and v.strip():
                return v
            if isinstance(v, dict) and isinstance(v.get("text"), str):
                return v["text"]
        for v in obj.values():
            t = find_text(v)
            if t: return t
    elif isinstance(obj, list):
        for v in obj:
            t = find_text(v)
            if t: return t
    return ""


def fetch_changelog(token):
    """Post creati negli ultimi 28 giorni (registrati da quando è stato dato il consenso)."""
    import time, datetime
    since = int((time.time() - 27 * 86400) * 1000)
    rows, kinds, start = [], {}, since
    for _ in range(50):
        qs = urllib.parse.urlencode({"q": "memberAndApplication", "startTime": start, "count": 50})
        req = urllib.request.Request(f"{CHANGELOG}?{qs}", headers={
            "Authorization": f"Bearer {token}", "Linkedin-Version": "202312", "X-Restli-Protocol-Version": "2.0.0"})
        try:
            with urllib.request.urlopen(req, timeout=60) as r:
                data = json.load(r)
        except urllib.error.HTTPError as e:
            DIAG["registro_attivita"] = f"{e.code} {e.read().decode('utf-8', 'replace')[:160]}"
            break
        els = data.get("elements", [])
        if not els:
            break
        last = start
        for ev in els:
            res, method = str(ev.get("resourceName", "")), str(ev.get("method", ""))
            kinds[f"{res}:{method}"] = kinds.get(f"{res}:{method}", 0) + 1
            last = max(last, int(ev.get("processedAt") or ev.get("capturedAt") or last))
            if res.lower() not in POST_RESOURCES:
                continue
            act = ev.get("activity") or ev.get("processedActivity") or {}
            when = int(ev.get("processedAt") or ev.get("capturedAt") or 0)
            pid = post_id(str(act.get("id") or ev.get("resourceId") or ""))
            if method.upper() == "DELETE":
                if pid: CHANGES["delete"][pid] = max(when, CHANGES["delete"].get(pid, 0))
                continue
            if method.upper() == "UPDATE":
                text = find_text(act)
                if pid and text and when >= CHANGES["update"].get(pid, (0, ""))[0]:
                    CHANGES["update"][pid] = (when, text)
                continue
            if method.upper() != "CREATE":
                continue
            text = find_text(act)
            urn = str(act.get("id") or ev.get("resourceId") or "")
            if urn and not urn.startswith("urn:"):
                urn = f"urn:li:{'share' if res.lower() == 'shares' else 'ugcPost'}:{urn}"
            ms = (act.get("created") or {}).get("time") or act.get("createdAt") or ev.get("capturedAt") or 0
            date = datetime.datetime.utcfromtimestamp(int(ms) / 1000).strftime("%Y-%m-%d %H:%M:%S") if ms else ""
            rows.append({"Date": date, "ShareLink": f"https://www.linkedin.com/feed/update/{urn}/" if urn else "",
                         "ShareCommentary": text, "SharedUrl": ""})
        if last <= start or len(els) < 50:
            break
        start = last + 1
    # solo i conteggi dei post: il file è pubblico, niente messaggi, inviti o "mi piace"
    DIAG["eventi_registro"] = {k: v for k, v in kinds.items() if k.split(":")[0].lower() in POST_RESOURCES}
    return rows


def pick(row, *names):
    low = {k.lower().replace(" ", ""): v for k, v in row.items()}
    for n in names:
        v = low.get(n.lower().replace(" ", ""))
        if v not in (None, ""):
            return str(v)
    return ""


def paragraphs(raw):
    lines = raw.replace("\r", "").split("\n")
    wrapped = sum(1 for l in lines[1:] if l.startswith('"') and l.endswith('"'))
    quirky = len(lines) > 1 and wrapped >= (len(lines) - 1) * 0.5
    out = []
    for i, l in enumerate(lines):
        if quirky:
            if i > 0 and l.startswith('"'): l = l[1:]
            if i < len(lines) - 1 and l.endswith('"'): l = l[:-1]
        out.append(l.strip())
    tags = []
    while out and (out[-1] == "" or re.fullmatch(r"(#\S+\s*)+", out[-1])):
        tags = re.findall(r"#(\S+)", out[-1]) + tags
        out.pop()
    return [p for p in out if p], tags


def clean_title(t):
    t = t.replace("**", "").strip()
    return re.sub(r'^[^\w"“«(]+', "", t).strip()


def short(t, n):
    if len(t) <= n: return t
    return t[:n].rsplit(" ", 1)[0].rstrip(",;:") + "…"


def slugify(t):
    t = unicodedata.normalize("NFKD", t).encode("ascii", "ignore").decode().lower()
    out = ""
    for w in re.sub(r"[^a-z0-9]+", "-", t).strip("-").split("-"):
        if len(out) + len(w) + 1 > 60: break
        out = (out + "-" + w).strip("-")
    return out or "post"


def area_for(text, tags):
    hay = (text + " " + " ".join(tags)).lower()
    tagtxt = " ".join(tags).lower()
    score = {}
    for a, words in AREA_WORDS.items():
        score[a] = sum(hay.count(w) for w in words) + 3 * sum(tagtxt.count(w) for w in words)
    best = max(score, key=score.get)
    return best if score[best] >= 3 else "Attualità"


def norm_text(s):
    return re.sub(r"\W+", "", s.lower())[:160]


def post_id(link):
    """Numero identificativo del post, uguale in tutti i formati di link di LinkedIn."""
    m = re.findall(r"\d{15,}", urllib.parse.unquote(link or ""))
    return m[-1] if m else ""


EXCLUDED = ROOT / "scripts" / "esclusi.txt"


def titolo_e_corpo(body):
    """Dal testo del post ricava titolo, paragrafi dell'articolo ed estratto."""
    first = body[0]
    if len(first) <= 125 and len(body) > 1 and not first.startswith("http"):
        title, rest = clean_title(first), body[1:]
    else:
        if first.startswith("http") and len(body) > 1:
            body = body[1:]; first = body[0]
        title = clean_title(short(re.split(r"(?<=[.!?])\s", first)[0], 110)); rest = body
    excerpt = short(re.sub(r"https?://\S+", "", rest[0].replace("**", "")).strip(), 190)
    return title, rest, excerpt


def risincronizza(posts, rows, applica):
    """Confronto completo con la copia attuale dei post su LinkedIn (non solo gli ultimi 28 giorni).

    Aggiorna i testi modificati su LinkedIn (indirizzo, data e area restano uguali) e segnala gli articoli
    che su LinkedIn non risultano più: questi NON vengono tolti in automatico, si decide a mano.
    """
    attuali = {}
    for r in rows:
        pid, raw = post_id(pick(r, "ShareLink", "Share Link", "Link")), pick(r, "ShareCommentary", "Share Commentary", "Commentary", "Text")
        if pid and raw: attuali[pid] = raw
    full = lambda t: re.sub(r"\W+", "", t.lower())
    cambiati, mancanti = [], []
    for i, p in enumerate(posts):
        pid = post_id(p["linkedin"])
        if pid not in attuali:
            mancanti.append(p); continue
        body, tags = paragraphs(attuali[pid])
        body = anonimizza.paragrafi(body)
        tags = [t for t in tags if not anonimizza.TAG_VIETATI.search(t)]
        if not body or len(" ".join(body)) < MIN_CHARS:
            continue
        title, rest, excerpt = titolo_e_corpo(body)
        if full(" ".join(rest)) != full(" ".join(p["testo"])) or full(title) != full(p["titolo"]):
            cambiati.append(p["titolo"])
            if not applica:   # nella prova mostra cosa cambierebbe, paragrafo per paragrafo
                import difflib
                prima, dopo = [p["titolo"]] + p["testo"], [title] + rest
                for riga in difflib.unified_diff(prima, dopo, lineterm="", n=0):
                    if riga[:1] in "+-" and not riga.startswith(("+++", "---")):
                        log(f"    {'sito    ' if riga[0] == '-' else 'linkedin'} | {riga[1:][:170]}")
            if applica:
                posts[i] = dict(p, titolo=title, estratto=excerpt, testo=rest, hashtag=tags[:6] or p["hashtag"])
    log(f"Confronto completo: {len(attuali)} post su LinkedIn, {len(cambiati)} articoli con testo diverso"
        f"{' (aggiornati)' if applica else ' (solo prova, nessuna modifica)'}, {len(mancanti)} articoli non trovati su LinkedIn.")
    for t in cambiati[:40]: log("  testo diverso:", t)
    for p in mancanti[:40]: log("  non trovato su LinkedIn:", p["data"], "·", p["titolo"], "·", p["linkedin"])
    return cambiati if applica else []


def applica_modifiche(posts):
    """Riporta sul sito i post modificati o cancellati su LinkedIn (dal registro attività degli ultimi 28 giorni)."""
    by_id = {post_id(p["linkedin"]): p for p in posts}
    removed, updated = [], []
    for pid, when in CHANGES["delete"].items():
        p = by_id.get(pid)
        if p and when >= CHANGES["update"].get(pid, (0, ""))[0]:
            posts.remove(p); removed.append(p); by_id.pop(pid)
    for pid, (when, raw) in CHANGES["update"].items():
        p = by_id.get(pid)
        if not p:
            continue
        body, tags = paragraphs(raw)
        body = anonimizza.paragrafi(body)
        tags = [t for t in tags if not anonimizza.TAG_VIETATI.search(t)]
        if not body or len(" ".join(body)) < MIN_CHARS:
            continue
        title, rest, excerpt = titolo_e_corpo(body)
        new = dict(p, titolo=title, estratto=excerpt, testo=rest, hashtag=tags[:6] or p["hashtag"])
        if new != p:   # indirizzo, data e area restano quelli di prima: i link già condivisi continuano a funzionare
            posts[posts.index(p)] = new; updated.append(new)
    if removed:   # un post cancellato non deve tornare con le copie in ritardo di LinkedIn
        old = EXCLUDED.read_text() if EXCLUDED.exists() else ""
        EXCLUDED.write_text(old.rstrip("\n") + ("\n" if old.strip() else "") + "\n".join(p["linkedin"] for p in removed) + "\n")
    return removed, updated


def main():
    token = os.environ.get("LINKEDIN_TOKEN", "").strip()
    if not token:
        log("ERRORE: manca il segreto LINKEDIN_TOKEN."); sys.exit(1)
    posts = json.load(open(POSTS, encoding="utf-8"))
    known_links = {post_id(p["linkedin"]) for p in posts}
    if EXCLUDED.exists():
        known_links |= {post_id(l) for l in EXCLUDED.read_text().split() if post_id(l)}
    known_text = {norm_text(" ".join(p["testo"])) for p in posts} | {norm_text(" ".join(p["testo"][1:])) for p in posts}
    slugs = {p["slug"] for p in posts}

    rows = fetch_shares(token) + fetch_changelog(token)
    log(f"LinkedIn ha restituito {len(rows)} post.")
    if rows:
        log("Campi disponibili:", ", ".join(sorted(k for k in rows[0] if not k.startswith("_"))))

    dates = sorted(pick(r, "Date", "Created", "Created At")[:10] for r in rows)
    status = {"post_ricevuti_da_linkedin": len(rows), "campi": sorted(k for k in rows[0] if not k.startswith("_")) if rows else [],
              "post_piu_recente_su_linkedin": dates[-1] if dates else None, "articoli_sul_sito": None}
    removed, updated = applica_modifiche(posts)
    modo = os.environ.get("RISINCRONIZZA", "no")
    if modo in ("prova", "applica"):
        snapshot_rows = [r for r in rows if r.get("_fonte") == "copia"]
        rifatti = risincronizza(posts, snapshot_rows, modo == "applica")
        updated += [{"data": "", "titolo": t} for t in rifatti]
    added = []
    for r in rows:
        link = pick(r, "ShareLink", "Share Link", "Link")
        raw = pick(r, "ShareCommentary", "Share Commentary", "Commentary", "Text")
        date = pick(r, "Date", "Created", "Created At")[:10]
        if not raw or not re.match(r"\d{4}-\d{2}-\d{2}", date):
            continue
        body, tags = paragraphs(raw)
        body = anonimizza.paragrafi(body)
        tags = [t for t in tags if not anonimizza.TAG_VIETATI.search(t)]
        text = " ".join(body)
        if (len(text) < MIN_CHARS or post_id(link) in known_links or norm_text(text) in known_text
                or norm_text(" ".join(body[1:])) in known_text):
            continue
        title, rest, excerpt = titolo_e_corpo(body)
        slug = slugify(title)
        if slug in slugs: slug = f"{slug}-{date.replace('-', '')}"
        slugs.add(slug)
        shared = pick(r, "SharedUrl", "Shared Url", "SharedURL")
        post = {"slug": slug, "data": date, "area": area_for(text, tags), "titolo": title, "estratto": excerpt,
                "testo": rest, "hashtag": tags[:6], "linkedin": link,
                "fonte": "" if "linkedin.com" in shared else shared}
        posts.append(post); added.append(post)
        known_links.add(post_id(link)); known_text.add(norm_text(text)); known_text.add(norm_text(" ".join(rest)))

    status["articoli_sul_sito"] = len(posts)
    status["modificati_su_linkedin_e_aggiornati"] = len(updated)
    status["cancellati_su_linkedin_e_rimossi"] = len(removed)
    status["diagnosi"] = DIAG
    (ROOT / "stato-linkedin.json").write_text(json.dumps(status, ensure_ascii=False, indent=1) + "\n")
    for p in removed:
        log(f"Rimosso (cancellato su LinkedIn) {p['data']} · {p['titolo']}")
    for p in updated:
        log(f"Aggiornato (modificato su LinkedIn) {p['data']} · {p['titolo']}")
    if not (added or updated or removed):
        log("Nessun post nuovo, modificato o cancellato.")
        return
    posts.sort(key=lambda p: p["data"], reverse=True)
    json.dump(posts, open(POSTS, "w", encoding="utf-8"), ensure_ascii=False, indent=1)
    for p in added:
        log(f"Aggiunto [{p['area']}] {p['data']} · {p['titolo']}")


if __name__ == "__main__":
    main()
