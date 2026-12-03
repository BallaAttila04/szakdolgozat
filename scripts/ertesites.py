"""
Ertesites a monitor jelzeseirol GitHub Issue-val (7d).

A napi futas utan fut. A legutolso feldolgozott nap "szokatlanul magas /
alacsony" jelzeseire issue-t nyit; a GitHub errol e-mailt kuld a repo
gazdajanak, titkos kulcs nem kell (a workflow sajat GITHUB_TOKEN-je eleg).

v2 szabaly (egy esemeny = egy issue):
  - A futas MINDEN uj napjat idorendben vegignezi (allapot.json "uj_napok"),
    nem csak az utolsot: ket uj nap eseten a kozbulso nap jelzese sem vesz el.
  - Egy sorozat + jelzes (szokatlanul magas / alacsony / tartos emelkedes /
    tartos csokkenes) parhoz legfeljebb egy nyitott issue tartozik. Amig a
    jelzes fennall, NEM kap napi megjegyzest (egy esemenyrol ket level jon:
    nyitas es lezaras).
  - Ha a sorozat egy napon mar nem jelez, az issue lezarul, a lezaro
    megjegyzes megadja az esemeny elso es utolso napjat.
  - Unnepnapon es a tanulasi idoszakban nincs jelzes, es ez nem zar le issue-t.

Hasznalat:
    python ertesites.py                 # a workflowban, GH_TOKEN-nel
    python ertesites.py --szaraz        # csak kiirja, mit tenne
    python ertesites.py --teszt         # mesterseges teszt-jelzes (7d teszt)

Fuggoseg: a `gh` parancssori eszkoz (a GitHub-futtaton elore telepitve).
"""

import argparse
import json
import subprocess
import sys
from datetime import datetime, timezone
from pathlib import Path

import pandas as pd

from utak import KIMENET

try:
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")
except AttributeError:
    pass

MONITOR = KIMENET / "monitor"
CIMKE = "monitor-jelzes"
# v2: e-mailes ertesites csak a harom napi forgalmi sorozatra jar. A 7 napos
# megrakottsagi sorozatok gordulo osszegek, egy esemenyt napokig jeleznek, es a
# forgalmi jelzest ismetlik; ezek csak az iranyitopulton latszanak. Ha megis
# kellenek: ERTESITES_MEGRAKOTTSAG = True.
ERTESITES_MEGRAKOTTSAG = False
FAJLOK = ["jelzesek.csv"] + (["jelzesek_megrakottsag.csv"] if ERTESITES_MEGRAKOTTSAG else [])
OLDAL = "https://ballaattila04.github.io/szakdolgozat/#monitor"
DASHBOARD = "https://ballaattila04.github.io/szakdolgozat/dashboard.html"


def gh(*arg, szaraz=False, kimenet=False):
    if szaraz and not kimenet:
        print("  [szaraz] gh " + " ".join(arg))
        return ""
    r = subprocess.run(["gh", *arg], capture_output=True, text=True, encoding="utf-8")
    if r.returncode != 0:
        raise RuntimeError(f"gh {' '.join(arg[:2])}: {r.stderr.strip()}")
    return r.stdout


def cim(sorozat, jelzes, teszt=False):
    return f"[{'Monitor-teszt' if teszt else 'Monitor'}] {sorozat}: {jelzes}"


def napi_tablak(mappa: Path):
    """Az osszes jelzes-sor egy tablaban, es az ertesitendo napok listaja."""
    allapot = json.loads((mappa / "allapot.json").read_text(encoding="utf-8"))
    t = []
    for f in FAJLOK:
        if (mappa / f).exists():
            t.append(pd.read_csv(mappa / f, dtype={"datum": str}, keep_default_na=False))
    j = pd.concat(t, ignore_index=True) if t else pd.DataFrame()
    for c in ("tartos", "fo_ok", "megjegyzes"):
        if c not in j:
            j[c] = ""
    napok = allapot.get("uj_napok")
    if napok is None:                      # regi allapot.json: csak az utolso nap
        napok = [allapot["utolso_nap"]]
    return sorted(napok), j


def aktiv(j: pd.DataFrame, nap: str) -> list:
    """Az adott nap jelzesei: (cim-kulcs, sor). Egy sorbol ketto is lehet
    (napi kuszob es tartos valtozas egyszerre)."""
    ki = []
    egyiranyu = {"szokatlanul magas": "tartós emelkedés", "szokatlanul alacsony": "tartós csökkenés"}
    for r in j[j["datum"] == nap].to_dict("records"):
        napi = str(r["jelzes"]).startswith("szokatlanul")
        if napi:
            ki.append((r["jelzes"], r))
        # ha a tartos valtozas ugyanabba az iranyba mutat, mint az aznapi jelzes,
        # nem nyit kulon issue-t (egy esemenyrol egy level)
        if r.get("tartos") and not (napi and egyiranyu[r["jelzes"]] == r["tartos"]):
            ki.append((r["tartos"], r))
    return ki


def _szam(v, minta="{:.1f}"):
    try:
        return minta.format(float(v))
    except (TypeError, ValueError):
        return str(v)


def torzs(r, nap, jelzes):
    ok = f"\n\nFő ok: **{r['fo_ok']}**" if r.get("fo_ok") else ""
    megj = f"\n\n⚠ {r['megjegyzes']}" if r.get("megjegyzes") else ""
    return (f"A napi monitor jelzést adott: **{nap}**, {r['sorozat']}.\n\n"
            f"| érték | alapszint (4 hét azonos napja) | eltérés | aznapi küszöb |\n"
            f"|---|---|---|---|\n"
            f"| {_szam(r['ertek'], '{:.0f}')} | {_szam(r['alapszint'])} | "
            f"{_szam(r['elteres'], '{:+.1%}')} | ±{_szam(r['kuszob'], '{:.1%}')} |\n\n"
            f"Minősítés: **{jelzes}**.{ok}{megj}\n\n"
            f"Részletek: {OLDAL} · dashboard: {DASHBOARD}\n\n"
            f"_Automatikus értesítés (napi_monitor.yml). Amíg a jelzés fennáll, az issue "
            f"nem kap napi megjegyzést; amikor a sorozat már nem jelez, lezárul._")


def main():
    ap = argparse.ArgumentParser(description=__doc__,
                                 formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--mappa", type=Path, default=MONITOR)
    ap.add_argument("--szaraz", action="store_true", help="Semmit nem modosit a GitHubon")
    ap.add_argument("--teszt", action="store_true", help="Mesterseges teszt-jelzes")
    ap.add_argument("--napok", nargs="*", help="Ezeket a napokat nezi vegig (alap: allapot.json uj_napok)")
    args = ap.parse_args()

    if args.teszt:
        nap = datetime.now(timezone.utc).date().isoformat()
        j = pd.DataFrame([{"datum": nap, "sorozat": "Megrakott tanker (7 nap)", "ertek": 30,
                           "alapszint": 50.0, "elteres": -0.4, "kuszob": 0.25,
                           "jelzes": "szokatlanul alacsony", "tartos": "", "fo_ok": "", "megjegyzes": ""}])
        napok = [nap]
    else:
        napok, j = napi_tablak(args.mappa)
    if args.napok:
        napok = sorted(args.napok)
    print(f"Ertesitendo napok: {', '.join(napok) or '-'}")

    gh("label", "create", CIMKE, "--color", "D93F0B", "--force",
       "--description", "A napi forgalmi monitor automatikus jelzese", szaraz=args.szaraz)
    nyitott = json.loads(gh("issue", "list", "--label", CIMKE, "--state", "open",
                            "--json", "number,title,body", "--limit", "200",
                            szaraz=args.szaraz, kimenet=True) or "[]") if not args.szaraz \
        else []
    nyitott = {i["title"]: {"szam": i["number"], "kezdet": None} for i in nyitott}
    sorozatok = set(j["sorozat"]) if not j.empty else set()

    for nap in napok:
        akt = aktiv(j, nap)
        aktiv_cimek = set()
        for jelzes, r in akt:
            c = cim(r["sorozat"], jelzes, args.teszt)
            aktiv_cimek.add(c)
            if c in nyitott:
                if nyitott[c]["kezdet"] is None:
                    nyitott[c]["kezdet"] = "korábbi futás"
                nyitott[c]["utolso"] = nap
                print(f"  {nap}: #{nyitott[c]['szam']} tovabbra is fennall (nincs megjegyzes)")
                continue
            gh("issue", "create", "--title", c, "--label", CIMKE,
               "--body", torzs(r, nap, jelzes), szaraz=args.szaraz)
            nyitott[c] = {"szam": "uj", "kezdet": nap, "utolso": nap}
            print(f"  {nap}: uj issue: {c}")
        # lezaras: a sorozatnak van aznapi sora, es az mar nem jelez (unnepnap es
        # tanulasi idoszak nem zar le)
        napi = j[j["datum"] == nap]
        nem_zar = set(napi[napi["jelzes"].isin(["ünnepnap", "tanulási időszak",
                                                "nincs alapszint"])]["sorozat"])
        van_sor = set(napi["sorozat"])
        for c, info in list(nyitott.items()):
            if c in aktiv_cimek or c.startswith("[Monitor-teszt]") != args.teszt:
                continue
            sorozat = c.split("] ", 1)[1].rsplit(": ", 1)[0]
            if sorozat in sorozatok and sorozat in van_sor and sorozat not in nem_zar:
                tart = (f" A jelzés {info['kezdet']} – {info.get('utolso', '?')} között állt fenn."
                        if info.get("kezdet") and info["kezdet"] != "korábbi futás" else "")
                if info["szam"] == "uj":
                    # ugyanebben a futasban nyilt: a szamot le kell kerdezni
                    if args.szaraz:
                        print(f"  {nap}: [szaraz] lezarna: {c}")
                        del nyitott[c]
                        continue
                    lista = json.loads(gh("issue", "list", "--label", CIMKE, "--state", "open",
                                          "--json", "number,title", "--limit", "200", kimenet=True))
                    info["szam"] = next(i["number"] for i in lista if i["title"] == c)
                gh("issue", "close", str(info["szam"]), "--comment",
                   f"A(z) {nap} napon a sorozat már nem jelez – lezárva.{tart}", szaraz=args.szaraz)
                print(f"  {nap}: #{info['szam']} lezarva: {c}")
                del nyitott[c]
    return 0


if __name__ == "__main__":
    sys.exit(main())
