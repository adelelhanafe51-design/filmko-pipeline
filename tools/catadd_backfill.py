#!/usr/bin/env python3
"""tools/catadd_backfill.py — يبني tools/catadd/<id>.json من إصدارات GitHub نفسها، من غير فايربيز.

لكل إصدار `v-<id>` على الحسابات اللي في /tmp/accts.txt (أو REPO واحد لو الملف مش موجود):
  - ينزّل `<id>.mirrors.json` و `<id>.key2`
  - يفك key2 بـSEAL_KEY (openssl aes-256-cbc -pbkdf2) → مفتاح 32 بايت → k (base64)
  - يكتب doc بنفس شكل اللي كان بيروح لفايربيز:
    {id, doc: titles/<id>, title, fields:{published:true, quality, play<Q>, dl<Q>}, vm, k, ts}
  - الاسم من tools/title_name_from_meta.py (items_meta_dls.tsv) — لو مش لاقيه، الاسم = المعرّف
    (والحارس بعدها بيخفيه، فمفيش تايل مكسور)

مفيش كتابة لو الـdoc موجود بالفعل. الأخطاء بتتطبع ومش بتوقف الباقي.
env: SEAL_KEY, GH_TOKEN, REPO (اختياري)
"""
import glob
import json
from concurrent.futures import ThreadPoolExecutor
import os
import subprocess
import sys
import urllib.error
import urllib.request

OUT = os.environ.get("CATADD_DIR", "tools/catadd")
KEY = os.environ.get("SEAL_KEY", "")
HERE = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


def accts():
    rows = []
    try:
        for line in open("/tmp/accts.txt", encoding="utf-8"):
            line = line.strip()
            if "|" in line:
                repo, tok = line.split("|", 1)
                rows.append((repo, tok))
    except FileNotFoundError:
        pass
    if not rows and os.environ.get("REPO"):
        rows.append((os.environ["REPO"], os.environ.get("GH_TOKEN", "")))
    return rows


def gh(tok, path, raw=False):
    r = urllib.request.Request("https://api.github.com/" + path,
                               headers={"Authorization": "Bearer " + tok,
                                        "Accept": "application/octet-stream" if raw else "application/vnd.github+json"})
    with urllib.request.urlopen(r, timeout=90) as f:
        b = f.read()
        return b if raw else json.loads(b or b"{}")


def name_of(tid):
    try:
        out = subprocess.run([sys.executable, os.path.join(HERE, "tools/title_name_from_meta.py"), tid],
                             capture_output=True, text=True, timeout=60).stdout.strip()
        if out:
            p = out.split("\t")
            return p[0], (p[1] if len(p) > 1 else "")
    except Exception:
        pass
    return tid, ""


def key_of(repo, tok, release, tid):
    """k = base64(fك key2 بـSEAL_KEY). نفس اللي publish_ext بيعمله."""
    assets = {a["name"]: a["id"] for a in release.get("assets", [])}
    a = assets.get(tid + ".key2")
    if not a or not KEY:
        return ""
    raw = gh(tok, "repos/%s/releases/assets/%d" % (repo, a), raw=True)
    p = subprocess.run(["openssl", "enc", "-d", "-aes-256-cbc", "-pbkdf2", "-pass", "env:SEAL_KEY",
                        "-base64", "-A"], input=raw, capture_output=True, env=dict(os.environ, SEAL_KEY=KEY))
    if p.returncode != 0:
        return ""
    k2 = p.stdout
    return __import__("base64").b64encode(k2).decode() if len(k2) == 32 else ""


def main():
    os.makedirs(OUT, exist_ok=True)
    made = skipped = failed = 0
    jobs = []
    for repo, tok in accts():
        page = 1
        while True:
            try:
                rel = gh(tok, "repos/%s/releases?per_page=100&page=%d" % (repo, page))
            except Exception as e:
                print("list failed", repo, page, str(e)[:60])
                break
            if not rel:
                break
            for r in rel:
                tag = r.get("tag_name", "")
                if not tag.startswith("v-"):
                    continue
                tid = tag[2:]
                dst = os.path.join(OUT, tid + ".json")
                if os.path.exists(dst):
                    try:
                        old = json.load(open(dst, encoding="utf-8"))
                    except Exception:
                        old = {}
                    if old.get("tseed"):
                        skipped += 1
                        continue
                assets = {a["name"]: a["id"] for a in r.get("assets", [])}
                mirrors = {}
                if tid + ".mirrors.json" in assets:
                    try:
                        mirrors = json.loads(gh(tok, "repos/%s/releases/assets/%d" % (repo, assets[tid + ".mirrors.json"]), raw=True))
                    except Exception:
                        mirrors = {}
                vm = {k: v for k, v in mirrors.items() if not k.startswith("@") and isinstance(v, list)}
                if not vm:
                    failed += 1
                    print("no mirrors", tid)
                    continue
                fields = {"published": True}
                quals = []
                for key in vm:
                    q = key.rsplit("-", 1)[-1]
                    if q.isdigit():
                        quals.append(q)
                        fields["play" + q] = "flk://%s/%s-%s.flk" % (tid, tid, q)
                        fields["dl" + q] = vm[key][0] if vm[key] else ""
                if quals:
                    fields["quality"] = max(quals) + "p"
                nm, yr = name_of(tid)
                doc = {"id": tid, "doc": "titles/" + tid, "title": tid,
                       "tseed": {"id": tid, "name": nm, "year": yr, "type": "movie", "section": "ar_movie"},
                       "fields": fields, "vm": vm, "k": key_of(repo, tok, r, tid),
                       "ts": int(__import__("datetime").datetime.fromisoformat(
                           r["created_at"].replace("Z", "+00:00")).timestamp()),
                       "src": "backfill"}
                jobs.append((dst, doc))
            if len(rel) < 100:
                break
            page += 1
            if page > 8:
                break
    def write(job):
        dst, doc = job
        with open(dst, "w", encoding="utf-8") as f:
            json.dump(doc, f, ensure_ascii=False)
    with ThreadPoolExecutor(max_workers=8) as ex:
        list(ex.map(write, jobs))
    made = len(jobs)
    print("catadd_backfill: wrote=%d skipped=%d failed=%d" % (made, skipped, failed))
    return 0


if __name__ == "__main__":
    sys.exit(main())
