import sys, os, json, numpy as np, pandas as pd
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
os.environ.setdefault("OMNI_MODELS", "salida")
import c2_train_regime as C
import lightgbm as lgb
from sklearn.metrics import roc_auc_score
f=C.build_daily()
R={}
# 1) N_eff de los objetivos
def neff(x):
    x=pd.Series(x).dropna().values; n=len(x); x=x-x.mean(); v=(x*x).mean()
    s=0
    for k in range(1,min(200,n//3)):
        r=(x[:-k]*x[k:]).mean()/v
        if r<0.05: break
        s+=r*(1-k/n)
    return n, n/(1+2*s)
for y in ["y_dd10","y_rv10"]:
    n,ne=neff(f[y]); R[f"neff_{y}"]={"n":int(n),"n_eff":round(ne,1)}
d=f.y_dd10.dropna(); ep=((d==1)&(d.shift(1)!=1)).groupby(d.index.year).sum()
R["episodios_dd10_por_anio"]={int(k):int(v) for k,v in ep.items() if k>=2019}
# 2) Reproducir walk-forward y IC por block bootstrap del AUC (bloques de 20 dias)
NIV={"cpi_yoy","fed_funds","vix","hy_spread","nfci","curva_10y2y","fng"}
feats=[c for c in f.columns if not c.startswith("y_") and c!="btc" and c not in NIV]
P=[]
for y in sorted({y for y in f.index.year if y>=2019}):
    tr=f[(f.index>=pd.Timestamp(f"{y}-01-01")-pd.Timedelta(days=4*365))&(f.index<pd.Timestamp(f"{y}-01-01")-pd.Timedelta("11D"))].dropna(subset=["y_dd10","y_rv10","btc_rv_20"])
    te=f[f.index.year==y].dropna(subset=["y_dd10","y_rv10","btc_rv_20"])
    if len(tr)<500 or len(te)<30 or te.y_dd10.nunique()<2: continue
    c=lgb.LGBMClassifier(n_estimators=300,learning_rate=0.03,num_leaves=15,min_child_samples=40,subsample=0.8,subsample_freq=1,colsample_bytree=0.7,verbose=-1,random_state=0).fit(tr[feats],tr.y_dd10)
    P.append(pd.DataFrame({"p":c.predict_proba(te[feats])[:,1],"y":te.y_dd10,"rv":te.btc_rv_20},index=te.index))
P=pd.concat(P)
a_m=roc_auc_score(P.y,P.p); a_i=roc_auc_score(P.y,P.rv)
rng=np.random.default_rng(0); B=20; nb=len(P)//B; diffs=[];am=[]
for _ in range(1000):
    idx=np.concatenate([np.arange(s,s+B) for s in rng.integers(0,len(P)-B,nb)])
    Q=P.iloc[idx]
    if Q.y.nunique()<2: continue
    m=roc_auc_score(Q.y,Q.p); i=roc_auc_score(Q.y,Q.rv); am.append(m); diffs.append(m-i)
R["auc_global_reproducido"]={"modelo":round(a_m,3),"ingenuo":round(a_i,3),
  "IC95_modelo":[round(np.percentile(am,2.5),3),round(np.percentile(am,97.5),3)],
  "IC95_dif_modelo_menos_ingenuo":[round(np.percentile(diffs,2.5),3),round(np.percentile(diffs,97.5),3)]}
# 3) Fuga: test de etiquetas permutadas por bloques (si el modelo saca AUC>>0.5 con etiquetas barajadas => fuga)
perm=[]
for s in range(5):
    g=np.random.default_rng(s); f2=f.copy()
    blocks=np.array_split(np.arange(len(f2)),len(f2)//30); g.shuffle(blocks); order=np.concatenate(blocks)
    f2["y_dd10"]=f2.y_dd10.values[order]
    PP=[]
    for y in range(2019,2027):
        tr=f2[(f2.index>=pd.Timestamp(f"{y}-01-01")-pd.Timedelta(days=4*365))&(f2.index<pd.Timestamp(f"{y}-01-01")-pd.Timedelta("11D"))].dropna(subset=["y_dd10","btc_rv_20"])
        te=f2[f2.index.year==y].dropna(subset=["y_dd10","btc_rv_20"])
        if len(tr)<500 or te.y_dd10.nunique()<2: continue
        c=lgb.LGBMClassifier(n_estimators=300,learning_rate=0.03,num_leaves=15,min_child_samples=40,verbose=-1,random_state=0).fit(tr[feats],tr.y_dd10)
        PP.append(pd.DataFrame({"p":c.predict_proba(te[feats])[:,1],"y":te.y_dd10}))
    PP=pd.concat(PP); perm.append(round(roc_auc_score(PP.y,PP.p),3))
R["auc_con_etiquetas_permutadas"]=perm
# 4) Fuga por feature: correlacion feature(t) con retorno futuro vs pasado (asimetria sospechosa)
r=np.log(f.btc).diff(); fut=r.shift(-1); sus=[]
for c in feats:
    cf=f[c].corr(fut); cp=f[c].corr(r.shift(1))
    if pd.notna(cf) and abs(cf)>0.08: sus.append((c,round(cf,3),round(cp,3)))
R["features_corr_retorno_manana_mayor_0.08"]=sus
# 5) HMM: regimen de ayer cambia al agregar datos? (suavizado = no causal)
import joblib
from hmmlearn.hmm import GaussianHMM
cols=[c for c in C.HMM_FEATS if c in f]; X=f[cols].dropna(); Z=((X-X.mean())/X.std()).clip(-6,6).values
m=GaussianHMM(n_components=4,covariance_type="diag",n_iter=300,random_state=0).fit(Z)
full=m.predict(Z); cambios=0; tot=0
for cut in range(len(Z)-400,len(Z),20):
    part=m.predict(Z[:cut]); cambios+=int(part[-1]!=full[cut-1]); tot+=1
R["hmm_regimen_ultimo_dia_cambia_con_datos_futuros"]=f"{cambios}/{tot}"
json.dump(R,open("resultado.json","w"),indent=1,default=str)
print(json.dumps(R,indent=1,default=str))
