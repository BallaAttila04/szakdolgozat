"""
Napi forgalmi monitor: kapuvonal-atkelesek naponkent, alapszint es jelzes.

A pipeline.py utan fut. Minden validalt naprol (a Parquet-tarolobol) a
kapuvonal.py logikajaval kiszamolja az atkeleseket, es egy kis, gitben
tarolhato tablaba fuzi:

  outputs/monitor/kapuvonal_napi.csv   datum, kapu, irany, csoport, atkeles
  outputs/monitor/jelzesek.csv         naponkent, sorozatonkent: ertek,
                                       alapszint, elteres, kuszob, jelzes
  outputs/monitor/allapot.json         utolso nap, frissites ideje, kuszobok

A nyers es a napi Parquet NEM kerul a repoba, csak ez a harom fajl.

Alapszint: az elozo 4 het azonos hetnapjanak (d-7, d-14, d-21, d-28)
mediánja; legalabb MIN_ALAPNAP ilyen nap kell, kulonben nincs jelzes.
Jelzes (v2, jelzesek_v2): a standardizalt elteres (ertek - alapszint) /
sqrt(alapszint) a CSAK korabbi napokbol tanult robusztus szoras
KUSZOB_SZORZO_V2-szeresen kivul esik; mellette ketoldalu CUSUM a tartos
valtozasra, unnepnap-kezeles es fo ok (ld. a "v2 jelzesi szabaly" szakaszt).
A v1 szabaly (jelzesek(): |ertek / alapszint - 1| > KUSZOB_SZORZO x 1,4826 x
MAD a teljes idosorbol) a dolgozat 89d4af3 allapota; a backtest.py ezt meri.

A figyelt sorozatok a kereskedelmi (teherhajo + tanker) atkelesek kapunkent
es a ket kapu osszesen - a szabadidos hajozas a csatornalezarasra
erzeketlen (ld. szamok.md, "Napszaki ingadozas").

Hasznalat:
    python monitor.py                      # minden uj validalt nap
    python monitor.py --felulir            # az egesz tabla ujraszamolasa
    python monitor.py --napok 2026-07-15 2026-07-16
"""

import argparse
import csv
import json
import os
import sys
from datetime import date, datetime, timedelta, timezone
from pathlib import Path

import numpy as np
import pandas as pd

from utak import KIMENET
from kapuvonal import KAPUK, feldolgoz, folyoso
from pipeline import NAPLO_CSV, SEMA, TAROLO, parquet_ut
import megrakottsag

try:
    sys.stdout.reconfigure(encoding="utf-8", errors="replace", line_buffering=True)
except AttributeError:
    pass

# --- Parameterek ----------------------------------------------------------

MONITOR = KIMENET / "monitor"
KERESKEDELMI = ["Teherhajó", "Tanker"]
OSSZES = "Mindkét kapu"

ALAP_HETEK = 4         # az elozo 4 het azonos hetnapja (a feladatleiras szerint)
MIN_ALAPNAP = 3        # 4-bol legalabb 3 meglevo nap kell az alapszinthez
# 2 x robusztus szoras: normalis eloszlasnal a napok ~95%-a ezen belul esik,
# vagyis rendes ingadozas mellett kb. 20 naponta 1 teves jelzes sorozatonkent.
KUSZOB_SZORZO = 2.0
MAD_SKALA = 1.4826     # MAD -> szoras normalis eloszlasnal


def napi_aggregatum(nap: date, tarolo: Path, folyosok, ki: Path = MONITOR) -> pd.DataFrame:
    pq = parquet_ut(tarolo, nap)
    atk, _ = feldolgoz(pq, folyosok)
    # a megrakottsagi mutatohoz: merules-tortenet es reszletes atkelesek,
    # amig a napi Parquet meg megvan (a futtaton utana torlodik)
    megrakottsag.napi_frissites(nap.isoformat(), pq, atk, ki)
    if atk.empty:
        return pd.DataFrame(columns=["datum", "kapu", "irany", "csoport", "atkeles"])
    g = atk.groupby(["kapu", "irany", "csoport"]).size().reset_index(name="atkeles")
    g.insert(0, "datum", nap.isoformat())
    return g


def sorozatok(tabla: pd.DataFrame) -> pd.DataFrame:
    """Naponkent a figyelt sorozatok erteke (datum x sorozat)."""
    k = tabla[tabla["csoport"].isin(KERESKEDELMI)]
    s = k.pivot_table(index="datum", columns="kapu", values="atkeles",
                      aggfunc="sum", fill_value=0)
    for kapu in KAPUK:
        if kapu not in s:
            s[kapu] = 0
    s = s.reindex(sorted(tabla["datum"].unique()), fill_value=0)
    s[OSSZES] = s[list(KAPUK)].sum(axis=1)
    return s[list(KAPUK) + [OSSZES]]


def jelzesek(s: pd.DataFrame):
    """Alapszint, relativ elteres, adatbol szamolt kuszob, jelzes."""
    idx = {date.fromisoformat(d): d for d in s.index}
    sorok = []
    for nev in s.columns:
        for d, dstr in idx.items():
            alap = [s.at[idx[d - timedelta(weeks=w)], nev]
                    for w in range(1, ALAP_HETEK + 1) if d - timedelta(weeks=w) in idx]
            ertek = int(s.at[dstr, nev])
            sor = {"datum": dstr, "sorozat": nev, "ertek": ertek,
                   "alapnapok": len(alap), "alapszint": "", "elteres": ""}
            if len(alap) >= MIN_ALAPNAP and np.median(alap) > 0:
                m = float(np.median(alap))
                sor["alapszint"] = m
                sor["elteres"] = ertek / m - 1
            sorok.append(sor)
    j = pd.DataFrame(sorok)

    kuszob, zaj = {}, {}
    for nev, g in j[j["elteres"] != ""].groupby("sorozat"):
        e = g["elteres"].astype(float).to_numpy()
        mad = float(np.median(np.abs(e - np.median(e))))
        kuszob[nev] = KUSZOB_SZORZO * MAD_SKALA * mad
        zaj[nev] = {"napok": len(e), "median_abs_elteres": float(np.median(np.abs(e))),
                    "robusztus_szoras": MAD_SKALA * mad,
                    "p90_abs_elteres": float(np.percentile(np.abs(e), 90))}

    def minosit(r):
        if r["elteres"] == "" or r["sorozat"] not in kuszob:
            return "nincs alapszint"
        if r["elteres"] > kuszob[r["sorozat"]]:
            return "szokatlanul magas"
        if r["elteres"] < -kuszob[r["sorozat"]]:
            return "szokatlanul alacsony"
        return "normál"
    j["kuszob"] = j["sorozat"].map(kuszob)
    j["jelzes"] = j.apply(minosit, axis=1)
    for c in ("alapszint", "elteres", "kuszob"):
        j[c] = pd.to_numeric(j[c], errors="coerce").round(4)
    return j, kuszob, zaj


# --- v2 jelzesi szabaly ------------------------------------------------------
#
# A v1 (jelzesek(), a dolgozat 89d4af3 allapota) negy ponton valtozik:
#  1. A kuszob csak a mult napokbol tanul (bovulo ablak): a d nap minositese
#     a d elotti napokbol szamolt kuszobot hasznalja, ezert egy korabbi nap
#     minositese kesobb mar nem valtozik (K13). Az elso MIN_TANULO nap
#     alapszinttel "tanulasi idoszak", ilyenkor nincs jelzes.
#  2. Darabszam-alapu proba: a napi atkelesszam veletlen ingadozasa a szam
#     negyzetgyokevel no, ezert az elterest a varhato ertek gyokevel
#     standardizaljuk (z = (x - mu) / sqrt(mu), kvazi-Poisson), es a
#     tulszorast a multbol becsuljuk. Kisebb varhato szamnal igy a relativ
#     kuszob magatol szelesebb. A nem darabszam sorozatnal (volumen) marad a
#     relativ elteres.
#  3. Tartos valtozas: ketoldalu CUSUM a standardizalt elteresen (k, h), a
#     napi forgalmi sorozatokon. Egy enyhe, de napokig tarto eltolodast is
#     jelez, amit a napi kuszob nem lat.
#  4. Unnepnap: a dan munkaszuneti napok (es szenteste, szilveszter) nem
#     jeleznek, es kimaradnak az alapszintbol es a tanulasbol; helyettuk
#     tovabbi hetekre nezunk vissza (legfeljebb ALAP_HETEK_MAX).
# Minden jelzeshez a fo_ok() megadja, melyik kapu / hajotipus / irany adja
# az elteres legnagyobb reszet.

SZABALY_VERZIO = 2
# A v2 kuszobszorzoja a standardizalt elteresen. A bovulo ablak a nyugodtabb
# nyari napokbol tanul, ezert 2,0-val tobbet jelezne, mint a v1; a szorzot
# a monitor_v2_osszevetes.py meresei alapjan valasztottuk: valos adaton a
# jelzesi arany nagyjabol a v1-e (a ket kapu egyutt kisebb, a Nagy-Balti-ov
# kisebb mertekben nagyobb), a ketnapos +/-30%-os esemenyt nagyjabol
# ugyanannyiszor eszleli (a ket kapu egyutt 3-4 szazalekponttal kevesebbszer).
# 2,0-nal tobbet jelez, 2,5-nel sok esemenyt elszalaszt (kalibracio_szorzo.txt).
KUSZOB_SZORZO_V2 = 2.25
ALAP_HETEK_MAX = 8      # unnepnap miatt ennyi hetre nezhet vissza az alapszint
MIN_TANULO = 21         # ennyi korabbi standardizalt elteres kell a kuszobhoz
KOZEPRE = True          # a z a mult elteresek mediánjahoz kepest (False: nullahoz)
CUSUM_K = 0.5           # a CUSUM toleranciaja (z-egysegben)
CUSUM_H = 5.0           # a CUSUM jelzesi hatara (z-egysegben)


def _husvet(ev: int) -> date:
    """Husvetvasarnap (Gergely-naptar, anonim algoritmus)."""
    a, b, c = ev % 19, ev // 100, ev % 100
    d, e = b // 4, b % 4
    f = (b + 8) // 25
    g = (b - f + 1) // 3
    h = (19 * a + b - d - g + 15) % 30
    i, k = c // 4, c % 4
    l_ = (32 + 2 * e + 2 * i - h - k) % 7
    m = (a + 11 * h + 22 * l_) // 451
    ho = (h + l_ - 7 * m + 114) // 31
    nap = (h + l_ - 7 * m + 114) % 31 + 1
    return date(ev, ho, nap)


def unnepnapok(ev: int) -> dict:
    """Dan munkaszuneti napok (a 2024 ota megszunt Store Bededag nelkul),
    plusz szenteste, szilveszter es az alkotmany napja (a legtobb munkahely
    zarva). A 2025-2026-os kitolto napokon ezeken a napi elteres atlagosan
    nagyobb volt, kulonosen karacsonykor es ujevkor (ld. monitor_v2_osszevetes)."""
    h = _husvet(ev)
    return {date(ev, 1, 1): "újév", h - timedelta(3): "nagycsütörtök",
            h - timedelta(2): "nagypéntek", h: "húsvét", h + timedelta(1): "húsvéthétfő",
            h + timedelta(39): "áldozócsütörtök", h + timedelta(49): "pünkösd",
            h + timedelta(50): "pünkösdhétfő", date(ev, 6, 5): "alkotmány napja",
            date(ev, 12, 24): "szenteste", date(ev, 12, 25): "karácsony",
            date(ev, 12, 26): "karácsony másnapja", date(ev, 12, 31): "szilveszter"}


def _unnep(d: date):
    return unnepnapok(d.year).get(d)


def jelzesek_v2(s: pd.DataFrame, darab=None, cusum=True, unnep=True, min_tanulo=None,
                kozepre=None, szorzo=None):
    """v2 jelzes minden sorozatra (datum x sorozat tabla, mint a v1-nel).

    darab: azon sorozatok halmaza, amelyek darabszamok (None = mind).
    Kimenet oszlopai: a v1-eseken (datum, sorozat, ertek, alapnapok,
    alapszint, elteres, kuszob, jelzes) tul z, tartos, unnep, alap_datumok.
    A kuszob itt naponkenti, relativ ertekben (a z-kuszob atszamolva).
    """
    darab = set(s.columns) if darab is None else set(darab)
    min_tanulo = MIN_TANULO if min_tanulo is None else min_tanulo
    kozepre = KOZEPRE if kozepre is None else kozepre
    szorzo = KUSZOB_SZORZO_V2 if szorzo is None else szorzo
    napok = [date.fromisoformat(d) for d in s.index]
    van = set(napok)
    sorok, zaj = [], {}
    for nev in s.columns:
        multbeli, sp, sn = [], 0.0, 0.0
        for d in napok:
            dstr = d.isoformat()
            x = float(s.at[dstr, nev])
            un = _unnep(d) if unnep else None
            alap = []
            for w in range(1, ALAP_HETEK_MAX + 1):
                b = d - timedelta(weeks=w)
                if b in van and not (unnep and _unnep(b)):
                    alap.append(b)
                if len(alap) == ALAP_HETEK:
                    break
            sor = {"datum": dstr, "sorozat": nev, "ertek": x, "alapnapok": len(alap),
                   "alapszint": np.nan, "elteres": np.nan, "kuszob": np.nan, "z": np.nan,
                   "jelzes": "nincs alapszint", "tartos": "", "unnep": un or "",
                   "alap_datumok": ";".join(b.isoformat() for b in alap)}
            vals = [float(s.at[b.isoformat(), nev]) for b in alap]
            if len(vals) >= MIN_ALAPNAP and np.median(vals) > 0:
                mu = float(np.median(vals))
                sor["alapszint"] = mu
                sor["elteres"] = x / mu - 1
                skala = np.sqrt(mu) if nev in darab else mu
                r = (x - mu) / skala
                if un:
                    sor["jelzes"] = "ünnepnap"
                elif len(multbeli) < min_tanulo:
                    sor["jelzes"] = "tanulási időszak"
                else:
                    e = np.asarray(multbeli)
                    c = float(np.median(e)) if kozepre else 0.0
                    sd = MAD_SKALA * float(np.median(np.abs(e - c)))
                    if sd > 0:
                        z = (r - c) / sd
                        sor["z"] = z
                        sor["kuszob"] = szorzo * sd * skala / mu
                        sor["jelzes"] = ("szokatlanul magas" if z > szorzo else
                                         "szokatlanul alacsony" if z < -szorzo else "normál")
                        if cusum:
                            sp, sn = max(0.0, sp + z - CUSUM_K), max(0.0, sn - z - CUSUM_K)
                            if sp > CUSUM_H:
                                sor["tartos"], sp, sn = "tartós emelkedés", 0.0, 0.0
                            elif sn > CUSUM_H:
                                sor["tartos"], sp, sn = "tartós csökkenés", 0.0, 0.0
                        zaj[nev] = {"napok": len(e) + 1, "robusztus_szoras": sd,
                                    "kozep": c, "skala": "darab" if nev in darab else "relativ"}
                if not un:
                    multbeli.append(r)
            sorok.append(sor)
    j = pd.DataFrame(sorok)
    for c in ("alapszint", "elteres", "kuszob", "z"):
        j[c] = pd.to_numeric(j[c], errors="coerce").round(4)
    utolso = (j.dropna(subset=["kuszob"]).groupby("sorozat")["kuszob"].last().to_dict()
              if j["kuszob"].notna().any() else {})
    return j, utolso, zaj


def fo_ok(j: pd.DataFrame, tabla: pd.DataFrame, reszletes: pd.DataFrame = None):
    """Jelzett soronkent: melyik osszetevo (kapu, hajotipus, irany) adja az
    elteres legnagyobb reszet, az alapszint napjain mert mediánhoz kepest.
    Ha a reszletes atkelesi tabla elerheto, jelzi azt is, ha aznap egy hajo
    harmasnal tobbszor kelt at ugyanazon a kapun (ellenorizendo)."""
    k = tabla[tabla["csoport"].isin(KERESKEDELMI)]
    p = k.pivot_table(index="datum", columns=["kapu", "csoport", "irany"],
                      values="atkeles", aggfunc="sum", fill_value=0)
    ok, megj = [], []
    for r in j.itertuples():
        if not (str(r.jelzes).startswith("szokatlanul") or r.tartos) or r.datum not in p.index:
            ok.append("")
            megj.append("")
            continue
        oszl = [c for c in p.columns if r.sorozat == OSSZES or c[0] == r.sorozat]
        alap = [d for d in str(r.alap_datumok).split(";") if d in p.index]
        if not alap:
            ok.append("")
            megj.append("")
            continue
        delta = p.loc[r.datum, oszl] - p.loc[alap, oszl].median()
        teljes = r.ertek - r.alapszint
        irany = 1 if (r.jelzes == "szokatlanul magas" or r.tartos == "tartós emelkedés"
                      or (not str(r.jelzes).startswith("szokatlanul") and teljes > 0)) else -1
        c = (delta * irany).idxmax()
        reszarany = delta[c] / teljes if teljes else float("nan")
        hol = "" if r.sorozat != OSSZES else f"{c[0]}, "
        ok.append(f"{hol}{c[1].lower()} {c[2]} felé: {delta[c]:+.0f}"
                  + (f" (az eltérés {reszarany:.0%}-a)" if reszarany == reszarany
                     and 0 < reszarany <= 5 else ""))
        m = ""
        if reszletes is not None and not reszletes.empty:
            x = reszletes[(reszletes["datum"] == r.datum)
                          & reszletes["csoport"].isin(KERESKEDELMI)
                          & ((reszletes["kapu"] == r.sorozat) | (r.sorozat == OSSZES))]
            if not x.empty:
                n = x.groupby(["MMSI", "kapu"]).size()
                if n.max() >= 3:
                    m = f"ellenőrizendő: egy hajó {int(n.max())} átkelése aznap"
        megj.append(m)
    j = j.copy()
    j["fo_ok"], j["megjegyzes"] = ok, megj
    return j


def atomi_csv(df: pd.DataFrame, ut: Path):
    tmp = ut.with_suffix(".tmp")
    df.to_csv(tmp, index=False, encoding="utf-8")
    os.replace(tmp, ut)


def main():
    ap = argparse.ArgumentParser(description=__doc__,
                                 formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--tarolo", type=Path, default=TAROLO)
    ap.add_argument("--pipeline-naplo", type=Path, default=NAPLO_CSV)
    ap.add_argument("--ki", type=Path, default=MONITOR)
    ap.add_argument("--napok", nargs="*", help="Csak ezek a napok (YYYY-MM-DD)")
    ap.add_argument("--felulir", action="store_true",
                    help="A mar a tablaban levo napokat is ujraszamolja")
    args = ap.parse_args()
    args.ki.mkdir(parents=True, exist_ok=True)
    tabla_ut = args.ki / "kapuvonal_napi.csv"

    tabla = (pd.read_csv(tabla_ut, dtype={"datum": str}) if tabla_ut.exists()
             else pd.DataFrame(columns=["datum", "kapu", "irany", "csoport", "atkeles"]))
    meglevo = set(tabla["datum"])

    # Csak validalt nap kerulhet be: ha a pipeline aznap hibas volt, a tabla
    # (es igy az oldal) a korabbi jo allapoton marad.
    with args.pipeline_naplo.open(encoding="utf-8") as fh:
        validalt = {s["nap"] for s in csv.DictReader(fh)
                    if s["statusz"] == "validalt" and str(s.get("sema")) == str(SEMA)}
    jeloltek = sorted(args.napok) if args.napok else sorted(validalt)
    uj = [d for d in jeloltek if d in validalt
          and parquet_ut(args.tarolo, date.fromisoformat(d)).exists()
          and (args.felulir or d not in meglevo)]
    kimaradt = [d for d in (args.napok or []) if d not in validalt]
    print(f"Monitor: {len(meglevo)} nap mar a tablaban, {len(uj)} uj/ujraszamolando"
          + (f"; NEM validalt, kihagyva: {', '.join(kimaradt)}" if kimaradt else ""))

    if uj:
        folyosok = {n: folyoso(*v) for n, v in KAPUK.items()}
        uj_sorok = []
        for d in uj:
            print(f"\n{d}:")
            uj_sorok.append(napi_aggregatum(date.fromisoformat(d), args.tarolo, folyosok, args.ki))
        tabla = pd.concat([tabla[~tabla["datum"].isin(uj)]] + uj_sorok, ignore_index=True)
        tabla = tabla.sort_values(["datum", "kapu", "irany", "csoport"]).reset_index(drop=True)
        tabla["atkeles"] = tabla["atkeles"].astype(int)
        atomi_csv(tabla, tabla_ut)

    if tabla.empty:
        print("A tabla ures, nincs mit kiertekelni.")
        return 1

    s = sorozatok(tabla)
    # A hivatalos jelzes a v2. A v1 (a dolgozat szabalya, jelzesek()) bemenete es
    # kimenete a v2 bevezetese elotti allapotban (2026-11-30) a *_v1 fajlokban
    # rogzitve marad; a backtest.py azokat hasznalja.
    j, kuszob, zaj = jelzesek_v2(s)
    resz_ut = args.ki / megrakottsag.RESZLETES.name
    reszletes = pd.read_csv(resz_ut, dtype={"datum": str}) if resz_ut.exists() else None
    j = fo_ok(j, tabla, reszletes)
    atomi_csv(j.drop(columns=["alap_datumok"]), args.ki / "jelzesek.csv")

    # Megrakottsag: 7 napos gordulo ablakon; a gordulo ertek mar simitott, ezert
    # itt nincs CUSUM, es az unnepnap sem kulon eset (a 7 napbol egy nap)
    mk, mz, mparam = {}, {}, {}
    if resz_ut.exists():
        _, mkusz, mt = megrakottsag.szamol(args.ki)
        ms = megrakottsag.gordulo_sorozatok(mt, list(s.index))
        if not ms.empty:          # 7 napnal rovidebb idosoron meg nincs gordulo ertek
            darab = [c for c in ms.columns if "volumen" not in c.lower()]
            mj, mk, mz = jelzesek_v2(ms, darab=darab, cusum=False, unnep=False)
            mj["fo_ok"], mj["megjegyzes"] = "", ""
            atomi_csv(mj.drop(columns=["alap_datumok"]), args.ki / "jelzesek_megrakottsag.csv")
        mparam = {k: round(v, 4) for k, v in mkusz.items()}

    allapot = {
        "utolso_nap": s.index.max(),
        "napok_szama": len(s),
        "elso_nap": s.index.min(),
        # az ebben a futasban feldolgozott uj napok: az ertesites ezeket nezi vegig
        "uj_napok": sorted(uj),
        "frissitve_utc": datetime.now(timezone.utc).isoformat(timespec="seconds"),
        "kuszob": {k: round(v, 4) for k, v in kuszob.items()},
        "zajszint": {k: {kk: round(vv, 4) if isinstance(vv, float) else vv
                         for kk, vv in v.items()} for k, v in zaj.items()},
        "alap_hetek": ALAP_HETEK, "min_alapnap": MIN_ALAPNAP,
        "kuszob_szorzo": KUSZOB_SZORZO,
        "szabaly_verzio": SZABALY_VERZIO, "kuszob_szorzo_v2": KUSZOB_SZORZO_V2, "alap_hetek_max": ALAP_HETEK_MAX,
        "min_tanulo": MIN_TANULO, "cusum_k": CUSUM_K, "cusum_h": CUSUM_H,
        "kuszob_megrakottsag": {k: round(v, 4) for k, v in mk.items()},
        "zajszint_megrakottsag": {k: {kk: round(vv, 4) if isinstance(vv, float) else vv
                                      for kk, vv in v.items()} for k, v in mz.items()},
        "megrakott_kuszob_relativ_merules": mparam,
        "gordulo_nap": megrakottsag.GORDULO_NAP,
    }
    (args.ki / "allapot.json").write_text(json.dumps(allapot, ensure_ascii=False, indent=1),
                                         encoding="utf-8")

    print(f"\nIdosor: {allapot['elso_nap']} - {allapot['utolso_nap']} ({len(s)} nap), "
          f"{len(tabla):,} sor a tablaban")
    for nev in s.columns:
        if nev in kuszob:
            print(f"  {nev:<14} kuszob az utolso napon ±{kuszob[nev]:.1%}  "
                  f"({zaj[nev]['napok']} tanulonap)")
    jel = j[j["jelzes"].str.startswith("szokatlanul") | (j["tartos"] != "")]
    print(f"\nJelzett nap-sorozat parok (v2): {len(jel)}")
    for r in jel.itertuples():
        print(f"  {r.datum} {r.sorozat:<14} {r.ertek:>4.0f} vs {r.alapszint:>6.1f}  "
              f"({r.elteres:+.1%})  {r.jelzes} {r.tartos}  {r.fo_ok}")
    print(f"\n-> {tabla_ut}\n-> {args.ki / 'jelzesek.csv'}\n-> {args.ki / 'allapot.json'}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
