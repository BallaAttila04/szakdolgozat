"""
A monitor v1 es v2 jelzesi szabalyanak osszevetese (a v2 javaslat merese).

  A. valos adaton: jelzesek aranya sorozatonkent (a v2 tanulasi idoszaka utani napokon)
  B. kétnapos +/-30%-os injektalt esemeny eszlelese (mint a dolgozat K4-e)
  C. tartos -15%-os, 21 napos eltolodas eszlelese es kesese (napi jelzes vagy CUSUM)
  D. stabilitas: a 2026-10-22-ig tartó adaton es a teljes adaton szamolt
     minosites eltérese a kozos napokon
  E. unnepnapok a 2025-01-01 - 2026-05-31 kozotti 516 napos soron
  F. ide-oda szures: a v1 es a v2 kapuvonal-tabla jelzesei az erintett napokon

Bemenet: outputs/monitor/kapuvonal_napi.csv (v2, ide-oda szurt),
         outputs/monitor/kapuvonal_napi_v1.csv, a Hormuz-kitolto napok atkelesei.
Kimenet: outputs/monitor_v2/osszevetes_*.csv es a kepernyo.
Hasznalat: python scripts/monitor_v2_osszevetes.py [--proba 200]
"""
import argparse, contextlib, io, sys
from pathlib import Path
import numpy as np, pandas as pd
sys.path.insert(0, str(Path(__file__).resolve().parent))
with contextlib.redirect_stdout(io.StringIO()):
    import monitor as M
from utak import KIMENET

KI = KIMENET / "monitor_v2"
SOR = ["Nagy-Balti-öv", "Øresund", M.OSSZES]


def v1(s):
    return M.jelzesek(s)[0]


def v2(s, **kw):
    return M.jelzesek_v2(s, **kw)[0]


def jelez(j):
    return j["jelzes"].astype(str).str.startswith("szokatlanul")


def esemeny(s, sorozat, napok, szorzo):
    t = s.copy().astype(float)
    t.loc[napok, sorozat] = np.round(t.loc[napok, sorozat] * szorzo)
    return t


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--proba", type=int, default=150)
    ap.add_argument("--seed", type=int, default=1)
    ap.add_argument("--kitoltes", type=Path, default=KIMENET / "hormuz/kitoltes/atkelesek.csv",
                    help="a Hormuz-kitolto napok atkelesei (nincs a kodtarban, a helyi gepen van)")
    ap.add_argument("--csak", nargs="*", default=list("ABCDEF"), help="csak ezek a reszek")
    a = ap.parse_args()
    KI.mkdir(parents=True, exist_ok=True)
    rng = np.random.default_rng(a.seed)
    tab2 = pd.read_csv(M.MONITOR / "kapuvonal_napi.csv", dtype={"datum": str})
    tab1 = pd.read_csv(M.MONITOR / "kapuvonal_napi_v1.csv", dtype={"datum": str})
    s2, s1 = M.sorozatok(tab2), M.sorozatok(tab1)
    valtozatok = {f"v2 (alap, szorzo {M.KUSZOB_SZORZO_V2})": {},
                  "v2, szorzo 2,0": {"szorzo": 2.0},
                  "v2, 42 tanulonap": {"min_tanulo": 42},
                  "v2, kozepre nelkul": {"kozepre": False}}

    j2 = v2(s2)
    kezd = j2[j2.jelzes.isin(["normál", "szokatlanul magas", "szokatlanul alacsony"])].datum.min()
    napok = [d for d in s2.index if d >= kezd]
    if "A" in a.csak:
        # A. valos adat
        sor = []
        for nev, j in [("v1 (dolgozat), szuretlen tabla", v1(s1)), ("v1, ide-oda szurt tabla", v1(s2))] + \
                [(n, v2(s2, **kw)) for n, kw in valtozatok.items()]:
            x = j[j.datum >= kezd]
            for sr in SOR:
                y = x[x.sorozat == sr]
                sor.append({"szabaly": nev, "sorozat": sr, "napok": len(y), "jelzes": int(jelez(y).sum()),
                            "arany": round(jelez(y).mean(), 4),
                            "teves_30_napra": round(jelez(y).mean() * 30, 2),
                            "tartos": int((y.get("tartos", pd.Series(dtype=str)) != "").sum())
                            if "tartos" in y else 0})
        A = pd.DataFrame(sor); A.to_csv(KI / "osszevetes_A_valos.csv", index=False)
        print(f"A. Valos adat, {kezd}-tol (a v2 tanulasi idoszaka utan):")
        print(A.pivot(index="szabaly", columns="sorozat", values="arany").round(3).to_string())

    if "B" in a.csak:
        # B. ketnapos +/-30% esemeny
        sor = []
        for sr in SOR:
            for szorzo in (1.3, 0.7):
                talal = {k: 0 for k in ["v1"] + list(valtozatok)}
                for _ in range(a.proba):
                    i = rng.integers(0, len(napok) - 1)
                    nn = napok[i:i + 2]
                    t = esemeny(s2, sr, nn, szorzo)
                    irany = "szokatlanul magas" if szorzo > 1 else "szokatlanul alacsony"
                    j = v1(t); talal["v1"] += bool(((j.sorozat == sr) & j.datum.isin(nn) & (j.jelzes == irany)).any())
                    for n, kw in valtozatok.items():
                        j = v2(t, cusum=False, **kw)
                        talal[n] += bool(((j.sorozat == sr) & j.datum.isin(nn) & (j.jelzes == irany)).any())
                for k, v in talal.items():
                    sor.append({"sorozat": sr, "esemeny": f"{szorzo - 1:+.0%}, 2 nap", "szabaly": k,
                                "eszleles": round(v / a.proba, 3)})
        B = pd.DataFrame(sor); B.to_csv(KI / "osszevetes_B_esemeny.csv", index=False)
        print("\nB. Ketnapos esemeny eszlelese:")
        print(B.pivot_table(index="szabaly", columns=["sorozat", "esemeny"], values="eszleles").round(2).to_string())

    if "C" in a.csak:
        # C. tartos -15%, 21 nap
        sor = []
        for sr in SOR:
            res = {"v1 napi": [], "v2 napi": [], "v2 CUSUM": [], "v2 napi vagy CUSUM": []}
            for _ in range(a.proba // 3):
                i = rng.integers(0, len(napok) - 21)
                nn = napok[i:i + 21]
                t = esemeny(s2, sr, nn, 0.85)
                j = v1(t); x = j[(j.sorozat == sr) & j.datum.isin(nn)]
                d1 = x[x.jelzes == "szokatlanul alacsony"].datum
                j = v2(t); x = j[(j.sorozat == sr) & j.datum.isin(nn)]
                d2 = x[x.jelzes == "szokatlanul alacsony"].datum
                dc = x[x.tartos == "tartós csökkenés"].datum
                for k, d in [("v1 napi", d1), ("v2 napi", d2), ("v2 CUSUM", dc),
                             ("v2 napi vagy CUSUM", pd.concat([d2, dc]))]:
                    res[k].append(nn.index(min(d)) + 1 if len(d) else None)
            for k, v in res.items():
                e = [x for x in v if x]
                sor.append({"sorozat": sr, "szabaly": k, "eszleles_21_napon_belul": round(len(e) / len(v), 3),
                            "median_keses_nap": float(np.median(e)) if e else None})
        C = pd.DataFrame(sor); C.to_csv(KI / "osszevetes_C_tartos.csv", index=False)
        print("\nC. Tartos -15%, 21 nap:")
        print(C.to_string(index=False))

    if "D" in a.csak:
        # D. stabilitas
        rov = s2[s2.index <= "2026-10-22"]
        sor = []
        for nev, f in [("v1", v1), ("v2", v2)]:
            a1, a2 = f(rov), f(s2)
            m = a1.merge(a2, on=["datum", "sorozat"], suffixes=("_okt", "_most"))
            sor.append({"szabaly": nev, "kozos_sorozatnap": len(m),
                        "atminosult": int((m.jelzes_okt != m.jelzes_most).sum())})
        D = pd.DataFrame(sor); D.to_csv(KI / "osszevetes_D_stabilitas.csv", index=False)
        print("\nD. Stabilitas (okt. 22-ig vs. teljes adat):"); print(D.to_string(index=False))

    if "E" in a.csak:
        # E. unnepnapok a 516 napos soron (ket kapu, kereskedelmi)
        fs = [a.kitoltes, KIMENET / "hormuz/kiterjesztett/atkelesek.csv",
              KIMENET / "hormuz/atkelesek.csv"]
        fs = [f for f in fs if f.exists()]
        if fs:
            d = pd.concat([pd.read_csv(f, usecols=["nap", "kapu", "csoport", "MMSI", "irany"]) for f in fs])
            d = d.drop_duplicates()
            d = d[d.csoport.isin(M.KERESKEDELMI)]
            h = d.groupby("nap").size().to_frame(M.OSSZES)
            h.index = h.index.astype(str)
            e1, e2 = v1(h), v2(h)
            un = e2[e2.unnep != ""][["datum", "unnep", "elteres"]]
            un = un.merge(e1[["datum", "jelzes"]], on="datum").rename(columns={"jelzes": "v1_jelzes"})
            un.to_csv(KI / "osszevetes_E_unnep.csv", index=False)
            print(f"\nE. Unnepnapok a {len(h)} napos 2025-2026-os soron (v1 jelzese; a v2 ezeken nem jelez):")
            print(un.to_string(index=False))
            print(f"   v1 jelzesek aranya unnepnapon {jelez(e1[e1.datum.isin(un.datum)]).mean():.0%}, "
                  f"egyeb napon {jelez(e1[~e1.datum.isin(un.datum)]).mean():.0%}")
        else:
            print("\nE. A kitolto napok atkelesei nincsenek meg, kihagyva.")

    if "F" in a.csak:
        # F. ide-oda
        x1, x2 = v1(s1), v1(s2)
        m = x1.merge(x2, on=["datum", "sorozat"], suffixes=("_szuretlen", "_szurt"))
        m = m[m.ertek_szuretlen != m.ertek_szurt]
        m[["datum", "sorozat", "ertek_szuretlen", "ertek_szurt", "jelzes_szuretlen", "jelzes_szurt"]].to_csv(
            KI / "osszevetes_F_ide_oda.csv", index=False)
        print("\nF. Ide-oda szures hatasa (v1 szaballyal):")
        print(m[["datum", "sorozat", "ertek_szuretlen", "ertek_szurt", "jelzes_szuretlen", "jelzes_szurt"]].to_string(index=False))


if __name__ == "__main__":
    main()
