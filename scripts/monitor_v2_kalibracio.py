"""A v2 kuszobszorzo kalibracioja (2,0 / 2,25 / 2,5): jelzesi arany a valos adaton es
ketnapos +/-30%-os injektalt esemeny eszlelese. Kimenet: outputs/monitor_v2/kalibracio_szorzo.txt
Megjegyzes: a v2 a KUSZOB_SZORZO_V2-t hasznalja; a futtatashoz a szorzo=k parametert adja at."""
import sys, contextlib, io, numpy as np, pandas as pd
sys.path.insert(0,'.')
with contextlib.redirect_stdout(io.StringIO()):
    import monitor as M
s2=M.sorozatok(pd.read_csv(M.MONITOR/'kapuvonal_napi.csv',dtype={'datum':str}))
SOR=['Nagy-Balti-öv','Øresund',M.OSSZES]
rng=np.random.default_rng(1)
for k in (2.0,2.25,2.5):
    j=M.jelzesek_v2(s2,cusum=False,szorzo=k)[0]; x=j[j.datum>='2026-07-14']
    ar={sr: round(x[x.sorozat==sr].jelzes.str.startswith('szokatlanul').mean(),3) for sr in SOR}
    napok=[d for d in s2.index if d>='2026-07-14']; det={}
    for sr in SOR:
        for sz in (1.3,0.7):
            hit=0
            for _ in range(80):
                i=rng.integers(0,len(napok)-1); nn=napok[i:i+2]; t=s2.copy().astype(float); t.loc[nn,sr]=np.round(t.loc[nn,sr]*sz)
                jj=M.jelzesek_v2(t,cusum=False,szorzo=k)[0]; ir='szokatlanul magas' if sz>1 else 'szokatlanul alacsony'
                hit+=bool(((jj.sorozat==sr)&jj.datum.isin(nn)&(jj.jelzes==ir)).any())
            det[f'{sr[:6]} {sz-1:+.0%}']=round(hit/80,2)
    print(k,'jelzesi arany',ar,'eszleles',det,flush=True)
